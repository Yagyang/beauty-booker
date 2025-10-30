import os, json, csv, io
from dotenv import load_dotenv
load_dotenv()
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash, Response
from datetime import datetime, timedelta, timezone
from supabase import create_client, Client   # ? needed for REST API access
from zoneinfo import ZoneInfo
import resend
from urllib.parse import urlparse
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address 
import resend

try:
    import stripe
    from stripe.error import SignatureVerificationError  # type: ignore[attr-defined]
except Exception:
    stripe = None
    SignatureVerificationError = None

# --- Email/phone deep validation ---
try:
    import dns.resolver as dnsresolver
except Exception:
    dnsresolver = None

try:
    import phonenumbers
    from phonenumbers.phonenumberutil import NumberParseException
except Exception:
    phonenumbers = None

# Email deliverability (MX) helper
try:
    import dns.resolver  # pip install dnspython
except ImportError:
    dns = None

DISPOSABLE_DOMAINS = {
    "mailinator.com","tempmail.com","10minutemail.com","guerrillamail.com",
    "trashmail.com","yopmail.com","sharklasers.com",
}


# ----------------------------
# Stripe setup (add near top)
# ----------------------------
import os
import stripe

STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY")
STRIPE_PUBLISHABLE_KEY = os.getenv("STRIPE_PUBLISHABLE_KEY")
STRIPE_CURRENCY = (os.getenv("STRIPE_CURRENCY") or "gbp").lower()
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")  # optional

stripe_ready = bool(STRIPE_SECRET_KEY and STRIPE_PUBLISHABLE_KEY)
if stripe_ready:
    stripe.api_key = STRIPE_SECRET_KEY
# else: app.logger.warning("? Stripe not fully configured � payments disabled.")


def is_probably_deliverable_email(addr: str) -> bool:
    """
    Returns True if the domain has MX (or A/AAAA fallback) and is not disposable.
    This does NOT guarantee the specific mailbox exists, but filters obvious fakes.
    """
    if not addr or "@" not in addr:
        return False
    local, domain = addr.rsplit("@", 1)
    domain = domain.lower().strip()

    # Block common disposable domains
    if domain in DISPOSABLE_DOMAINS:
        return False

    # If dnspython not installed, fall back to True (don�t hard-fail)
    if dns is None:
        return True

    try:
        # Prefer MX; some small domains don�t have MX but accept mail on A
        answers = dns.resolver.resolve(domain, "MX", lifetime=2.5)
        if answers and len(answers) > 0:
            return True
    except Exception:
        pass

    # Fallback: check A/AAAA so we don�t block tiny domains with no MX record
    try:
        a_ok = False
        try:
            a_ok = len(dns.resolver.resolve(domain, "A", lifetime=2.0)) > 0
        except Exception:
            pass
        if not a_ok:
            a_ok = len(dns.resolver.resolve(domain, "AAAA", lifetime=2.0)) > 0
        return a_ok
    except Exception:
        return False


def email_domain_has_mx(email: str) -> bool:
    """
    Returns True iff the email's domain has MX (or fallback A) records.
    If dnspython isn't available, returns True (don�t block legit users).
    """
    try:
        parts = (email or "").rsplit("@", 1)
        if len(parts) != 2:
            return False
        domain = parts[1].strip().lower()
        if not domain:
            return False
        if not dnsresolver:
            # Library missing -> don't hard fail on server; front-end will still catch
            return True
        # First try MX
        answers = dnsresolver.resolve(domain, "MX")
        return len(list(answers)) > 0
    except Exception:
        # Fallback: try A/AAAA
        try:
            answers = dnsresolver.resolve(domain, "A")
            return len(list(answers)) > 0
        except Exception:
            try:
                answers = dnsresolver.resolve(domain, "AAAA")
                return len(list(answers)) > 0
            except Exception:
                return False


def phone_valid_gb(phone_raw: str) -> bool:
    """
    Validates a UK phone using libphonenumber.
    Accepts local/mobile formats and ensures it's a possible + valid number.
    """
    if not phonenumbers:
        # If the lib isn't installed, don't block; regex already runs.
        return True
    try:
        num = phonenumbers.parse(phone_raw, "GB")
        return phonenumbers.is_possible_number(num) and phonenumbers.is_valid_number(num)
    except NumberParseException:
        return False
    


import re

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9\s\-()]{7,20}$")




# --- Helper for Resend 'from' address ---
FROM_PARSE_RE = re.compile(r'^(?:"?([^"])"?\s)?<([^>]+)>$')




import os, requests
from flask import render_template

def _from_string() -> str:
    """
    Build a valid RFC822-style From header string for Resend.
    Accepts either:
      - RESEND_FROM / MAIL_FROM already like "Name <email@domain>"
      - or just an email "email@domain" and wraps it with BUSINESS_NAME
    """
    raw = os.getenv("MAIL_FROM") or os.getenv("RESEND_FROM") or "onboarding@resend.dev"
    if "<" in raw and ">" in raw:
        return raw.strip()
    name = os.getenv("BUSINESS_NAME", "Beauty Booker")
    return f"{name} <{raw.strip()}>"

def send_booking_email(to_email: str, booking: dict) -> None:
    """Send the booking confirmation email via Resend."""
    RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
    if not RESEND_API_KEY:
        print("?? EMAIL DEBUG: missing RESEND_API_KEY; skipping send")
        return

    # Render HTML template you already have
    html_body = render_template("email_booking.html", booking=booking)

    # Plain text fallback
    text_lines = [
        f"Hi {booking['name']},",
        "",
        "Your booking is confirmed ?",
        f"Date: {booking['date']} at {booking['time']}",
        f"Staff: {booking.get('staff_name') or 'Any Available Staff'}",
        f"Total: �{booking['total_price']:.2f} � {booking['total_minutes']} mins",
        f"Reference: {booking['booking_ref']}",
        f"Cancel link: {booking.get('cancel_link', '(none)')}",
        "",
        f"Thank you for choosing {os.getenv('BUSINESS_NAME', 'Beauty Booker')} ??",
    ]
    payment_summary = booking.get("payment_summary") or {}
    if payment_summary:
        amount = payment_summary.get("amount") or booking.get("total_price") or 0
        currency = (payment_summary.get("currency") or "GBP").upper()
        method_label = ""
        if payment_summary.get("card_brand"):
            method_label = f"{payment_summary.get('card_brand').title()} ���� {payment_summary.get('card_last4')}"
        text_lines.extend([
            "",
            "Payment Summary",
            f"Amount paid: {currency} {amount:.2f}",
            f"Method: {method_label or 'Card payment'}",
        ])
        if payment_summary.get("intent_id"):
            text_lines.append(f"Stripe reference: {payment_summary.get('intent_id')}")
        if payment_summary.get("receipt_url"):
            text_lines.append(f"Receipt: {payment_summary.get('receipt_url')}")

    text_body = "\n".join(text_lines)

    payload = {
        "from": _from_string(),          # <- critical fix: must be a single string
        "to": [to_email],
        "subject": f"Booking confirmed � {booking['date']} {booking['time']}",
        "text": text_body,
        "html": html_body,
    }

    resp = requests.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=15,
    )
    print("?? EMAIL DEBUG:", resp.status_code, resp.text)
    resp.raise_for_status()

def send_cancellation_email(to_email: str, booking: dict) -> None:
    """Send a cancellation notice via Resend."""
    RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
    if not RESEND_API_KEY:
        print("?? EMAIL DEBUG: missing RESEND_API_KEY; skipping send")
        return

    subject = f"Booking canceled - Ref {booking['booking_ref']}"

    refund_html = ""
    refund_text_lines: list[str] = []
    if booking.get("refunded"):
        refund_amount = float(booking.get("refund_amount") or 0)
        refund_currency = (booking.get("refund_currency") or STRIPE_CURRENCY or "GBP").upper()
        refund_html = (
            f'<p style=\"margin:16px 0 0 0\">A refund of {refund_currency} {refund_amount:.2f} has been issued. ' +
            'It may take 3-10 business days to appear on your statement.</p>'
        )
        refund_id = booking.get("refund_id")
        if refund_id:
            refund_html += (
                f'<p style=\"margin:6px 0 0 0;font-size:12px;color:#64748b;\">Stripe reference: {refund_id}</p>'
            )
        refund_reference = refund_id or booking.get("payment_intent_id", "")
        refund_text_lines.extend([
            f"Refund: {refund_currency} {refund_amount:.2f}",
            f"Stripe reference: {refund_reference}",
        ])

    html = f"""
    <div style=\"font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;padding:24px;background:#f8fafc\">
      <div style=\"max-width:560px;margin:auto;background:#ffffff;border:1px solid #e5e7eb;border-radius:12px;overflow:hidden\">
        <div style=\"padding:20px 24px;border-bottom:1px solid #f1f5f9\">
          <h2 style=\"margin:0;font-size:18px;\">Booking canceled</h2>
          <div style=\"font-size:12px;color:#64748b;margin-top:4px\">{os.getenv('BUSINESS_NAME','Beauty Booker')}</div>
        </div>
        <div style=\"padding:24px\">
          <p style=\"margin:0 0 10px 0\">Hi {booking['name']},</p>
          <p style=\"margin:0 0 16px 0\">We've canceled your booking.</p>
          <table style=\"width:100%;font-size:14px;border-collapse:collapse\">
            <tr><td style=\"padding:6px 0;color:#64748b\">Reference</td><td style=\"padding:6px 0;text-align:right\">{booking['booking_ref']}</td></tr>
            <tr><td style=\"padding:6px 0;color:#64748b\">Staff</td><td style=\"padding:6px 0;text-align:right\">{booking.get('staff_name','')}</td></tr>
            <tr><td style=\"padding:6px 0;color:#64748b\">When</td><td style=\"padding:6px 0;text-align:right\">{booking.get('when_str','')}</td></tr>
          </table>
          {refund_html}
        </div>
        <div style=\"padding:14px 24px;background:#f8fafc;border-top:1px solid #f1f5f9;color:#94a3b8;font-size:12px\">
          {os.getenv('BUSINESS_NAME','Beauty Booker')}
        </div>
      </div>
    </div>
    """

    text_lines = [
        "Booking canceled",
        "",
        f"Ref: {booking['booking_ref']}",
        f"Staff: {booking.get('staff_name','')}",
        f"When: {booking.get('when_str','')}",
    ]
    text_lines.extend(refund_text_lines)
    text = "\n".join(text_lines)

    payload = {
        "from": _from_string(),
        "to": [to_email],
        "subject": subject,
        "text": text,
        "html": html,
    }

    resp = requests.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=15,
    )
    print("?? EMAIL DEBUG:", resp.status_code, resp.text)
    resp.raise_for_status()




import resend

# Read once and set the SDK key globally
resend.api_key = os.getenv("RESEND_API_KEY", "")

# Optional helpers you already reference later
RESEND_FROM = os.getenv("RESEND_FROM", "")
RESEND_BCC = os.getenv("RESEND_BCC", "")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

# ---------------------------
# Load environment variables
# ---------------------------
load_dotenv()

# ---------------------------
# Initialize Supabase client
# ---------------------------
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")  # use service key, not anon key
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# ---------------------------
# Flask app setup
# ---------------------------
app = Flask(__name__)

# --- Security: session cookie hardening + env-aware flags ---
APP_ENV = os.getenv("APP_ENV", "development").lower()
IS_PROD = APP_ENV == "production"

app.config.update(
    SESSION_COOKIE_SECURE=IS_PROD,   # True in production (HTTPS required)
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",   # or "Strict" if you never embed admin in iframes
    PERMANENT_SESSION_LIFETIME=timedelta(hours=6),
)


def _origin_from(url: str) -> str:
    try:
        u = urlparse(url or "")
        if not u.scheme or not u.netloc:
            return ""
        return f"{u.scheme}://{u.netloc}"
    except Exception:
        return ""

IS_PROD = os.getenv("APP_ENV", "development").lower() == "production"
SUPABASE_ORIGIN = _origin_from(os.getenv("SUPABASE_URL", ""))
PUBLIC_ORIGIN   = _origin_from(os.getenv("PUBLIC_BASE_URL", ""))

# Base sources
SCRIPT_SRC = [
    "'self'",
    "https:",
    "'unsafe-inline'",
    "https://cdn.jsdelivr.net",
    "https://cdnjs.cloudflare.com",
    "https://unpkg.com",
]
STYLE_SRC  = ["'self'", "https:", "'unsafe-inline'"]  # keep inline styles for now
IMG_SRC    = ["'self'", "data:", "https:"]
FONT_SRC   = ["'self'", "data:", "https:"]

# Common CDNs / Google Fonts (remove if you don't use them)
STYLE_SRC += ["https://fonts.googleapis.com"]
FONT_SRC  += ["https://fonts.gstatic.com"]

# Connect targets (XHR/fetch)
CONNECT_SRC = ["'self'"]
if SUPABASE_ORIGIN:
    CONNECT_SRC.append(SUPABASE_ORIGIN)
CONNECT_SRC += ['https://api.stripe.com', 'https://r.stripe.com', 'https://m.stripe.network']

# Frame embedding rules
# If you embed this site elsewhere (or in a widget), add that origin here.
FRAME_ANCESTORS = ["'none'"]  # default: deny embedding
if PUBLIC_ORIGIN:
    # If you need to allow your own public site to embed an iframe of this app, uncomment:
    # FRAME_ANCESTORS = ["'self'", PUBLIC_ORIGIN]
    pass

FRAME_SRC = ["'self'", "https://js.stripe.com"]

CSP = (
    f"default-src 'self'; "
    f"script-src {' '.join(SCRIPT_SRC)}; "
    f"style-src {' '.join(STYLE_SRC)}; "
    f"img-src {' '.join(IMG_SRC)}; "
    f"connect-src {' '.join(CONNECT_SRC)}; "
    f"font-src {' '.join(FONT_SRC)}; "
    f"frame-src {' '.join(FRAME_SRC)}; "
    f"frame-ancestors {' '.join(FRAME_ANCESTORS)}; "
    f"base-uri 'self'; "
    f"form-action 'self'; "
)

@app.after_request
def set_security_headers(resp):
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-XSS-Protection"] = "0"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=(), payment=()"
    if IS_PROD:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    return resp
app.secret_key = os.getenv("FLASK_SECRET_KEY", "dev")

from datetime import timedelta

# ---------------------------
# Email helpers (HTML)
# ---------------------------
BUSINESS_NAME = os.getenv("BUSINESS_NAME", "Beauty Booker")
RESEND_FROM = os.getenv("RESEND_FROM", "onboarding@resend.dev")
RESEND_BCC = os.getenv("RESEND_BCC", "")  # optional
BRAND_COLOR = os.getenv("BRAND_COLOR", "#7c3aed")  # purple default
ACCENT_BG   = os.getenv("ACCENT_BG", "#f8f7fb")
LOGO_URL    = os.getenv("LOGO_URL", "")  # optional; leave empty to hide

STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
STRIPE_PUBLISHABLE_KEY = os.getenv("STRIPE_PUBLISHABLE_KEY", "").strip()
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
STRIPE_CURRENCY = (os.getenv("STRIPE_CURRENCY", "gbp") or "gbp").strip().lower()

def stripe_enabled() -> bool:
    return bool(stripe and STRIPE_SECRET_KEY and STRIPE_PUBLISHABLE_KEY)

if stripe_enabled():
    stripe.api_key = STRIPE_SECRET_KEY


def payment_summary_from_intent(intent_obj: dict, amount_fallback: float = 0.0) -> dict | None:
    """
    Build a lightweight summary for emails/pages from a Stripe PaymentIntent.
    """
    if not intent_obj:
        return None
    try:
        amount_minor = intent_obj.get("amount_received") or intent_obj.get("amount")
        if amount_minor is None:
            amount_minor = int(round(amount_fallback * 100))
        currency = (intent_obj.get("currency") or STRIPE_CURRENCY or "gbp").upper()
        charges = (intent_obj.get("charges") or {}).get("data") or []
        charge = charges[0] if charges else {}
        card = ((charge or {}).get("payment_method_details") or {}).get("card") or {}
        return {
            "intent_id": intent_obj.get("id"),
            "amount": float(amount_minor) / 100.0 if amount_minor is not None else amount_fallback,
            "currency": currency,
            "card_brand": card.get("brand"),
            "card_last4": card.get("last4"),
            "receipt_url": charge.get("receipt_url") if charge else None,
        }
    except Exception as exc:
        app.logger.debug(f"Payment summary build failed: {exc}")
        return {
            "intent_id": intent_obj.get("id"),
            "amount": amount_fallback,
            "currency": (intent_obj.get("currency") or STRIPE_CURRENCY or "gbp").upper(),
            "card_brand": None,
            "card_last4": None,
            "receipt_url": None,
        }

STATUS_PENDING_VERIFICATION = "pending_verification"
STATUS_PENDING_PAYMENT = "pending_payment"
STATUS_CONFIRMED = "confirmed"
STATUS_CANCELED = "canceled"
STATUS_PAYMENT_FAILED = "payment_failed"

PAYMENT_STATUS_PENDING = "pending"
PAYMENT_STATUS_PROCESSING = "processing"
PAYMENT_STATUS_PAID = "paid"
PAYMENT_STATUS_FAILED = "failed"
PAYMENT_STATUS_REFUNDED = "refunded"

def payment_status_from_intent(status: str) -> str:
    status = (status or "").lower()
    if status in ("succeeded",):
        return PAYMENT_STATUS_PAID
    if status in ("processing", "requires_action", "requires_confirmation", "requires_capture"):
        return PAYMENT_STATUS_PROCESSING
    if status in ("canceled",):
        return PAYMENT_STATUS_FAILED
    return PAYMENT_STATUS_PENDING


def _services_lines(services):
    # text fallback
    return ", ".join([f"{s['name']} (�{s['price']}, {s['duration']}m)" for s in services])

def _services_html(services):
    rows = []
    for s in services:
        rows.append(
            f"""<tr>
                  <td style="padding:6px 0 0 0;font-size:14px;line-height:20px;color:#111;">
                    <strong>{s['name']}</strong>
                    <span style="color:#666;"> � �{float(s['price']):.2f} � {int(s['duration'])}m</span>
                  </td>
                </tr>"""
        )
    return "\n".join(rows)

def _button(label, href, bg=None):
    if not href:
        return ""
    bg = bg or BRAND_COLOR
    return f"""
      <a href="{href}"
         style="display:inline-block;background:{bg};color:#fff;text-decoration:none;
                padding:12px 18px;border-radius:8px;font-weight:600;">
        {label}
      </a>"""

def build_booking_email_html(booking: dict) -> tuple[str, str, str]:
    """
    booking keys expected:
    - name, date, time, staff_name, total_price, total_minutes, services (list)
    - booking_ref, cancel_link, view_link (optional)
    Returns: (subject, html, text)
    """
    subject = f"Booking confirmed � {booking['date']} {booking['time']} � {booking.get('staff_name') or 'Any Staff'}"

    services_html = _services_html(booking["services"])
    services_text = _services_lines(booking["services"])
    cancel_btn = _button("Cancel booking", booking.get("cancel_link"))
    view_btn = _button("View booking", booking.get("view_link"), bg="#111827")

    header_logo = f"""
      <tr>
        <td style="padding:12px 0;">
          <img src="{LOGO_URL}" alt="{BUSINESS_NAME}" height="32" style="display:block;">
        </td>
      </tr>""" if LOGO_URL else ""

    html = f"""<!doctype html>
<html>
  <body style="margin:0;padding:0;background:#f3f4f6;">
    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
      <tr><td align="center" style="padding:32px 12px;">
        <table role="presentation" width="600" cellspacing="0" cellpadding="0" border="0"
               style="width:600px;max-width:100%;background:#fff;border-radius:12px;overflow:hidden;
                      box-shadow:0 1px 3px rgba(0,0,0,0.04),0 10px 15px rgba(0,0,0,0.05);">
          <tr>
            <td style="padding:24px 24px 0 24px;background:{ACCENT_BG};">
              {header_logo}
              <h1 style="margin:0 0 8px 0;font-size:22px;line-height:28px;color:#111;">
                Your booking is confirmed
              </h1>
              <p style="margin:0;font-size:14px;line-height:20px;color:#555;">
                Thanks for booking with <strong>{BUSINESS_NAME}</strong>, {booking['name']}!
              </p>
            </td>
          </tr>

          <tr>
            <td style="padding:20px 24px 8px 24px;">
              <table width="100%" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td style="font-size:14px;color:#374151;">Date & time</td>
                  <td align="right" style="font-size:14px;color:#111;"><strong>{booking['date']} {booking['time']}</strong></td>
                </tr>
                <tr>
                  <td style="font-size:14px;color:#374151;">Staff</td>
                  <td align="right" style="font-size:14px;color:#111;"><strong>{booking.get('staff_name') or 'Any Available Staff'}</strong></td>
                </tr>
                <tr>
                  <td style="font-size:14px;color:#374151;">Total</td>
                  <td align="right" style="font-size:14px;color:#111;"><strong>�{booking['total_price']:.2f} � {booking['total_minutes']}m</strong></td>
                </tr>
                <tr>
                  <td style="font-size:14px;color:#374151;">Reference</td>
                  <td align="right" style="font-size:14px;color:#111;"><strong>{booking['booking_ref']}</strong></td>
                </tr>
              </table>
            </td>
          </tr>

          <tr>
            <td style="padding:0 24px 8px 24px;">
              <h3 style="margin:12px 0 4px 0;font-size:16px;color:#111;">Services</h3>
              <table width="100%" cellspacing="0" cellpadding="0" border="0">
                {services_html}
              </table>
            </td>
          </tr>

          <tr>
            <td style="padding:20px 24px 28px 24px;">
              <div style="display:flex;gap:12px;">
                {view_btn} {cancel_btn}
              </div>
              <p style="margin:16px 0 0 0;font-size:12px;color:#6b7280;">
                Need changes? Reply to this email and we'll help.
              </p>
            </td>
          </tr>

          <tr>
            <td style="background:{ACCENT_BG};padding:16px 24px;">
              <p style="margin:0;font-size:12px;color:#6b7280;">
                � {datetime.now().year} {BUSINESS_NAME}. All rights reserved.
              </p>
            </td>
          </tr>
        </table>
      </td></tr>
    </table>
  </body>
</html>"""

    text = (
        f"Your booking is confirmed\n\n"
        f"Date/time: {booking['date']} {booking['time']}\n"
        f"Staff: {booking.get('staff_name') or 'Any Available Staff'}\n"
        f"Services: {services_text}\n"
        f"Total: �{booking['total_price']:.2f} � {booking['total_minutes']}m\n"
        f"Reference: {booking['booking_ref']}\n\n"
        f"View: {booking.get('view_link') or '-'}\n"
        f"Cancel: {booking.get('cancel_link') or '-'}\n"
    )

    return subject, html, text




# Your existing session auth helper
from auth_basic import init_auth, require_admin, login_admin, logout_admin, is_admin
init_auth(app)

# ---------------------------
# Supabase REST helpers
# ---------------------------
SUPABASE_URL  = os.getenv("SUPABASE_URL", "").rstrip("/")
SERVICE_KEY   = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")  # server-only
ANON_KEY      = os.getenv("SUPABASE_ANON_KEY", "")          # not used server-side

def _sb_headers(prefer=None):
    h = {
        "apikey": SERVICE_KEY or ANON_KEY,
        "Authorization": f"Bearer {SERVICE_KEY or ANON_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        h["Prefer"] = prefer
    return h

def sb_select(table, params=None):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    r = requests.get(url, headers=_sb_headers(), params=params or {})
    if not r.ok:
        raise RuntimeError(f"Supabase select error: {r.status_code} {r.text}")
    return r.json()

def sb_insert(table, rows):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    r = requests.post(url, headers=_sb_headers("return=representation"), json=rows)
    if not r.ok:
        raise RuntimeError(f"Supabase insert error: {r.status_code} {r.text}")
    return r.json()

def sb_update(table, match, values):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    r = requests.patch(url, headers=_sb_headers("return=representation"), params=match, json=values)
    if not r.ok:
        raise RuntimeError(f"Supabase update error: {r.status_code} {r.text}")
    return r.json()

def sb_delete(table, match):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    r = requests.delete(url, headers=_sb_headers(), params=match)
    if not r.ok:
        raise RuntimeError(f"Supabase delete error: {r.status_code} {r.text}")
    return True

# ---------------------------
# Data (unchanged)
# ---------------------------
REAL_STAFF = [
    {"id": "sarah", "name": "Sarah Johnson"},
    {"id": "lily",  "name": "Lily Cury"},
    {"id": "peter", "name": "Peter Lance"},
]
REAL_STAFF_IDS = {s["id"] for s in REAL_STAFF}



SERVICES = {
    "Hair": [
        {"id":"hair_straight","name":"Straight Cut","desc":"Classic straight cut for all hair lengths","duration":30,"price":5.00},
        {"id":"hair_u","name":"U Cut","desc":"Curved U-shaped cut for added volume","duration":35,"price":7.00},
        {"id":"hair_bob","name":"Bob Cut","desc":"Timeless bob cut, customized to your face shape","duration":40,"price":7.00},
        {"id":"hair_layer","name":"Layer Cut","desc":"Multi-layered cut for texture and movement","duration":45,"price":10.00},
        {"id":"hair_front_feather","name":"Front Feather Cut","desc":"Soft feathered layers around the face","duration":20,"price":4.00},
        {"id":"hair_fringe","name":"Fringe/Bangs","desc":"Professional fringe cutting and styling","duration":15,"price":4.00},
        {"id":"hair_feathers_layers","name":"Feathers & Layers","desc":"Combined feathering and layering technique","duration":50,"price":10.00},
        {"id":"hair_half_highlight","name":"Half Hair Highlight","desc":"Partial highlighting for subtle dimension","duration":120,"price":60.00},
        {"id":"hair_full_highlight","name":"Full Hair Highlight","desc":"Complete highlighting for dramatic transformation","duration":180,"price":80.00},
        {"id":"hair_balayage","name":"Balayage","desc":"Hand-painted highlights for natural-looking color","duration":150,"price":70.00},
    ],
    "Facials": [
        {"id":"facial_mini","name":"Mini Facial","desc":"Quick refresh facial for busy schedules","duration":20,"price":12.00},
        {"id":"facial_steam_black","name":"Steam & Black Heads","desc":"Deep pore cleansing","duration":15,"price":10.00},
        {"id":"facial_natural_gold","name":"Natural Gold","desc":"Gold-infused treatment","duration":35,"price":15.00},
        {"id":"facial_fruit","name":"Fruit Facial","desc":"Vitamin-rich enzyme facial","duration":40,"price":18.00},
        {"id":"facial_age_sensitive","name":"Age Sensitive","desc":"Gentle treatment","duration":40,"price":15.00},
        {"id":"facial_sensi_glow","name":"Sensi Glow","desc":"Brightening for sensitive skin","duration":45,"price":20.00},
        {"id":"facial_aroma_gold","name":"Aroma Gold","desc":"Aromatherapy facial","duration":45,"price":20.00},
        {"id":"facial_diamond","name":"Diamond","desc":"Diamond dust exfoliation","duration":50,"price":20.00},
    ],
    "Waxing": [
        {"id":"wax_eyebrows","name":"Eyebrows Wax","desc":"Precise eyebrow shaping","duration":10,"price":3.00},
        {"id":"wax_upper_lip","name":"Upper Lip Wax","desc":"Upper lip removal","duration":5,"price":1.00},
        {"id":"wax_chin","name":"Chin Wax","desc":"Chin hair removal","duration":5,"price":1.00},
        {"id":"wax_full_cheeks","name":"Full Cheeks Wax","desc":"Cheek area hair removal","duration":10,"price":4.00},
        {"id":"wax_forehead","name":"Forehead Wax","desc":"Hair line cleaning","duration":5,"price":1.00},
        {"id":"wax_nose","name":"Nose Wax","desc":"Nose hair trimming","duration":5,"price":1.00},
        {"id":"wax_neck","name":"Neck Wax","desc":"Neck area hair removal","duration":10,"price":2.00},
        {"id":"wax_full_face_normal","name":"Full Face Normal Wax","desc":"Complete facial hair removal","duration":25,"price":7.00},
        {"id":"wax_full_arms","name":"Full Arms Wax","desc":"Complete arm hair removal","duration":30,"price":20.00},
        {"id":"wax_half_arms","name":"Half Arms Wax","desc":"Lower/upper arm","duration":20,"price":12.00},
        {"id":"wax_full_legs","name":"Full Legs Wax","desc":"Complete leg hair removal","duration":40,"price":20.00},
        {"id":"wax_half_legs","name":"Half Legs Wax","desc":"Lower/upper leg","duration":25,"price":12.00},
    ],
    "Threading": [
        {"id":"thread_eyebrows","name":"Eyebrows Threading","desc":"Eyebrow shaping","duration":10,"price":2.00},
        {"id":"thread_upper_lip","name":"Upper Lip Threading","desc":"Upper lip threading","duration":5,"price":1.00},
        {"id":"thread_chin","name":"Chin Threading","desc":"Chin hair removal","duration":5,"price":1.00},
        {"id":"thread_full_cheeks","name":"Full Cheeks Threading","desc":"Complete cheek threading","duration":10,"price":4.00},
        {"id":"thread_forehead","name":"Forehead Threading","desc":"Hair line threading","duration":5,"price":1.00},
        {"id":"thread_neck","name":"Neck Threading","desc":"Neck area","duration":10,"price":2.00},
        {"id":"thread_tint_eyebrows","name":"Eyebrows Tint","desc":"Threading + tint","duration":10,"price":3.00},
        {"id":"thread_full_face","name":"Full Face Threading","desc":"Complete face","duration":20,"price":7.00},
        {"id":"thread_full_face_neck","name":"Full Face & Neck","desc":"Face and neck combo","duration":25,"price":8.00},
    ],
    "Massage": [
        {"id":"massage_full_body","name":"Full Body Massage","desc":"Relaxation massage","duration":60,"price":30.00},
        {"id":"massage_full_back","name":"Full Back Massage","desc":"Back and shoulders","duration":30,"price":15.00},
        {"id":"massage_lower_back","name":"Lower Back Massage","desc":"Targeted relief","duration":20,"price":8.00},
        {"id":"massage_neck_shoulders","name":"Neck & Shoulders","desc":"Stress relief","duration":20,"price":8.00},
        {"id":"massage_full_leg","name":"Full Leg Massage","desc":"Circulation","duration":30,"price":12.00},
        {"id":"massage_half_leg","name":"Half Leg Massage","desc":"Lower/upper leg","duration":20,"price":8.00},
        {"id":"massage_indian_head","name":"Indian Head Massage","desc":"Scalp & head","duration":30,"price":15.00},
    ],
    "Treatments": [
        {"id":"treat_hair_spa","name":"Hair Spa","desc":"Hair rejuvenation","duration":60,"price":25.00},
        {"id":"treat_conditioning","name":"Conditioning Treatment","desc":"Deep conditioning","duration":45,"price":20.00},
        {"id":"treat_manicure","name":"Manicure","desc":"Nail care","duration":40,"price":20.00},
        {"id":"treat_pedicure","name":"Pedicure","desc":"Foot & nail care","duration":60,"price":35.00},
        {"id":"treat_wash_finger_dry","name":"Wash & Finger Dry","desc":"Basic wash","duration":20,"price":8.00},
        {"id":"treat_wash_blow_dry","name":"Wash & Blow Dry","desc":"Professional blow dry","duration":30,"price":12.00},
        {"id":"treat_wash_straight_blow","name":"Wash Straight Blow Dry","desc":"Straightening","duration":40,"price":16.00},
        {"id":"treat_wash_curly_blow","name":"Wash Curly Blow Dry","desc":"Curly styling","duration":45,"price":18.00},
    ],
    
}
CAT_SLUGS = {
    "hair": "Hair",
    "facials": "Facials",
    "waxing": "Waxing",
    "threading": "Threading",
    "massage": "Massage",
    "treatments": "Treatments",
}

# ---------------------------
# Public routes
# ---------------------------
@app.get("/")
def home():
    return render_template("home.html")

@app.get("/services")
def services():
    view = request.args.get("view", "category")
    sort = request.args.get("sort", "name")
    return render_template("services.html", services=SERVICES, view=view, sort=sort)

@app.get("/services/<slug>")
def services_category(slug):
    cat = CAT_SLUGS.get(slug)
    if not cat or cat not in SERVICES:
        return render_template("category.html", cat_name=None, items=[]), 404
    sort = request.args.get("sort", "name")
    items = SERVICES[cat]
    if sort in ["name", "price", "duration"]:
        items = sorted(items, key=lambda x: x[sort])
    return render_template("category.html", cat_name=cat, items=items)


@app.get("/book")
def book():
    preselected = (request.args.get("service") or "").strip()
    embed = request.args.get("embed") == "1"
    staff = [
        {"id": "any", "name": "Any Available Staff", "rating": 5.0, "specialties": "All Services", "avatar": "img/hair.jpg"},
        {"id": "sarah", "name": "Sarah Johnson", "rating": 4.9, "specialties": "Hair Cutting, Styling, Coloring", "avatar": "img/hero.jpg"},
        {"id": "lily", "name": "Lily Cury", "rating": 4.8, "specialties": "Facials, Threading, Waxing", "avatar": "img/facial.jpg"},
        {"id": "peter", "name": "Peter Lance", "rating": 4.7, "specialties": "Massage, Treatments", "avatar": "img/massage.jpg"},
    ]
    return render_template(
        "book.html",
        services=SERVICES,
        staff=staff,
        preselected=preselected,
        embed=embed,
    )

@app.get("/dev/show-public-base")
def dev_show_public_base():
    return {"PUBLIC_BASE_URL": PUBLIC_BASE_URL}



@app.get("/test-email")
def test_email():
    import os, requests, json
    RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
    to_addr = os.getenv("MAIL_TO_TEST", "yshah1807@gmail.com")

    payload = {
        "from": "onboarding@resend.dev",          # hardcoded known-good
        "to": [to_addr],
        "subject": "Hello from Resend (local test)",
        "text": "This is a test."
    }

    print("DEBUG payload:", payload)  # see exactly what we send

    r = requests.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        data=json.dumps(payload)
    )
    print("DEBUG status:", r.status_code, r.text)
    ok = (200 <= r.status_code < 300)
    return {"ok": ok, "error": None if ok else r.text}

@app.get("/dev/send-email")
def dev_send_email():
    to = request.args.get("to")
    if not to:
        return {"ok": False, "error": "add ?to=someone@example.com"}, 400

    booking = {
        "name": "Test User",
        "date": "2025-10-20",
        "time": "12:00",
        "staff_name": "Any",
        "total_price": 10.0,
        "total_minutes": 30,
        "services": [{"name": "Test Service", "price": 10.0, "duration": 30}],
        "booking_ref": "TEST123456",
        "cancel_link": f"{os.getenv('PUBLIC_BASE_URL','')}/cancel?token=TEST",
        "view_link": f"{os.getenv('PUBLIC_BASE_URL','')}/view?ref=TEST",
    }

    print("ENV DEBUG � MAIL_FROM:", os.getenv("MAIL_FROM"))
    print("ENV DEBUG � RESEND_API_KEY length:", len(os.getenv("RESEND_API_KEY","")))

    try:
        send_booking_email(to, booking)
        return {"ok": True}
    except Exception as e:
        import traceback; traceback.print_exc()
        return {"ok": False, "error": str(e)}, 500


@app.get("/dev/resend-check")
def dev_resend_check():
    to = (request.args.get("to") or "").strip()
    if not to:
        return {"ok": False, "error": "missing ?to"}, 400
    api_key = (os.getenv("RESEND_API_KEY") or "").strip()
    payload = {"from": _from_string(), "to": [to], "subject": "Resend debug", "text": "Hello"}
    r = requests.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload, timeout=20,
    )
    return {"status_code": r.status_code, "body": r.text}, r.status_code

# Fix endpoint name so url_for('about') works
@app.route("/about", endpoint="about")
def about_page():
    return render_template("about.html")

@app.route("/contact", endpoint="contact")
def contact_page():
    return render_template("contact.html")

# ---------------------------
# Admin base path hardening
# ---------------------------
ADMIN_BASE = os.getenv("ADMIN_BASE", "admin").strip("/")
def ap(suffix: str) -> str:
    return f"/{ADMIN_BASE}{suffix}"

# ---------------------------
# API � create booking (REST)
# ---------------------------

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from uuid import uuid4
from flask import request, jsonify

LONDON = ZoneInfo("Europe/London")
UTC = ZoneInfo("UTC")
REAL_STAFF_IDS = {s["id"] for s in REAL_STAFF}
STAFF_BY_ID = {s["id"]: s["name"] for s in REAL_STAFF}

from datetime import datetime, timedelta

def check_business_hours(date_str: str, time_str: str, duration_min: int):
    """
    Returns (ok: bool, message: str|None).
    Closed Sundays.
    Mon-Fri: booking must finish by 18:00.
    Saturday: booking must finish by 17:00.
    """
    start = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    weekday = start.weekday()  # 0=Mon ... 6=Sun

    if weekday == 6:
        return False, "We�re closed on Sundays."

    cutoff_time = "18:00" if weekday <= 4 else "17:00"  # Mon�Fri else Sat
    cutoff = datetime.strptime(f"{date_str} {cutoff_time}", "%Y-%m-%d %H:%M")

    end = start + timedelta(minutes=int(duration_min or 0))
    if end > cutoff:
        return False, f"Booking must finish by {('6:00pm Mon-Fri' if weekday <= 4 else '5:00pm Saturday')}."
    return True, None


from datetime import datetime, timedelta, timezone
import os, json
from uuid import uuid4

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except Exception:
    ZoneInfo = None

# If you keep these elsewhere, remove here and use your existing definitions
REAL_STAFF_IDS = {"sarah", "lily", "peter"}
STAFF_BY_ID = {
    "sarah": "Sarah Johnson",
    "lily": "Lily Cury",
    "peter": "Peter Lance",
}

from datetime import datetime, timedelta, timezone
from uuid import uuid4
import json, os

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except Exception:
    ZoneInfo = None



@app.get("/api/availability")
def api_availability():
    """
    Returns booked slots between ?from=YYYY-MM-DD and ?to=YYYY-MM-DD (inclusive).
    Response: {"ok": true, "events": [{start, end, staff_id, staff_name}]}
    Times are ISO strings in UTC (what your DB stores).
    """
    date_from = (request.args.get("from") or "").strip()
    date_to   = (request.args.get("to") or "").strip()

    # basic guards
    try:
        _df = datetime.strptime(date_from, "%Y-%m-%d")
        _dt = datetime.strptime(date_to, "%Y-%m-%d")
    except Exception:
        return jsonify({"ok": False, "error": "Use ?from=YYYY-MM-DD&to=YYYY-MM-DD"}), 400

    # Build an inclusive day window in UTC (Z)
    start_iso = f"{date_from}T00:00:00Z"
    end_iso   = f"{date_to}T23:59:59Z"

    try:
        # include confirmed + pending states so the grid reflects holds
        q = (supabase.table("bookings")
             .select("start_at,end_at,staff_id,staff_name,status")
             .gte("start_at", start_iso)
             .lte("end_at", end_iso)
             .in_("status", [STATUS_CONFIRMED, STATUS_PENDING_VERIFICATION, STATUS_PENDING_PAYMENT, "pending"]))
        res = q.execute()
    except Exception as e:
        return jsonify({"ok": False, "error": f"Supabase error: {e}"}), 500

    rows = res.data or []
    events = []
    for r in rows:
        events.append({
            "start": r.get("start_at"),
            "end": r.get("end_at"),
            "staff_id": r.get("staff_id"),
            "staff_name": r.get("staff_name"),
            "status": r.get("status"),
        })

    return jsonify({"ok": True, "events": events})

@app.post("/api/bookings")
def api_bookings():
    import re, socket, os, requests
    from uuid import uuid4
    from datetime import datetime, timedelta, timezone

    # --- quick format guards (you already had these) ---
    EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    PHONE_RE = re.compile(r"^\+?[0-9\s\-()]{7,20}$")

    # ---- helpers (scoped to this view) ----
    def email_domain_has_mx(addr: str) -> bool:
        """
        True if the email's domain has an MX record.
        Tries dnspython (best). Falls back to simple A/AAAA resolve heuristic.
        """
        try:
            _, domain = addr.rsplit("@", 1)
        except ValueError:
            return False
        domain = domain.strip().lower()
        if not domain:
            return False

        try:
            import dns.resolver  # type: ignore
            resolver = dns.resolver.Resolver()
            resolver.lifetime = 2.0
            resolver.timeout  = 2.0
            answers = resolver.resolve(domain, "MX")
            return len(answers) > 0
        except Exception:
            try:
                socket.getaddrinfo(domain, 0)
                return True
            except Exception:
                return False

    # simple disposable domain list (extend as needed)
    DISPOSABLE_SUFFIXES = {
        "mailinator.com", "guerrillamail.com", "sharklasers.com",
        "yopmail.com", "tempmail.dev", "10minutemail.com",
    }
    def is_disposable(addr: str) -> bool:
        try:
            _, domain = addr.rsplit("@", 1)
            return domain.strip().lower() in DISPOSABLE_SUFFIXES
        except ValueError:
            return True

    def phone_valid_gb(number: str) -> bool:
        """
        UK validation:
        - Prefer phonenumbers library if available
        - Else regex for +44 / 0 prefixes and valid lengths
        """
        num = (number or "").strip()
        try:
            import phonenumbers  # type: ignore
            parsed = phonenumbers.parse(num, "GB")
            return phonenumbers.is_valid_number(parsed) and phonenumbers.region_code_for_number(parsed) == "GB"
        except Exception:
            gb_re = re.compile(
                r"""^(
                    (\+44\s?7\d{3}|\(?07\d{3}\)?)\s?\d{3}\s?\d{3} |      # UK mobile
                    (\+44\s?[1235-9]\d{1,3}|\(?0[1235-9]\d{1,3}\)?)      # UK area codes
                    (\s?\d{3,4}){2}
                )$""",
                re.VERBOSE,
            )
            return bool(gb_re.match(num))

    def send_verification_email(to_email: str, verify_link: str, booking: dict) -> None:
        """Send 'Confirm your booking' email via Resend using a polished HTML template."""
        RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
        if not RESEND_API_KEY:
            app.logger.warning("No RESEND_API_KEY; skip verification email")
            return

        # nice From header (uses your MAIL_FROM if set, else onboarding@resend.dev)
        from_hdr = (os.getenv("MAIL_FROM") or "onboarding@resend.dev").strip()

        subject = f"Confirm your booking � {booking['date']} {booking['time']}"

        # Render HTML email
        html = render_template(
            "email_verify.html",
            booking=booking,
            verify_link=verify_link,
            business_name=os.getenv("BUSINESS_NAME", "Beauty Booker"),
            now_year=datetime.now().year,
        )

        # Plain-text fallback
        text = (
            f"Hi {booking['name']},\n\n"
            f"Please confirm your booking by clicking the link below:\n{verify_link}\n\n"
            "After confirming you will be taken to a secure payment page to complete your booking.\n\n"
            "If you didn�t request this, you can ignore this email."
        )

        r = requests.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {RESEND_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "from": from_hdr,
                "to": [to_email],
                "subject": subject,
                "text": text,
                "html": html,
            },
            timeout=15,
        )
        app.logger.info("Verification email status: %s %s", r.status_code, r.text)
        r.raise_for_status()

   
   
    data = request.get_json(silent=True) or {}
    required = ["services", "staff", "date", "time", "name", "phone", "email"]
    missing = [k for k in required if k not in data or (isinstance(data[k], str) and not data[k].strip())]
    if missing:
        return jsonify({"ok": False, "error": f"Missing {', '.join(missing)}"}), 400

    # --- normalize strings safely ---
    for key in ["name", "phone", "email", "notes"]:
        if key in data and isinstance(data[key], str):
            data[key] = data[key].strip()
    data["email"] = (data.get("email") or "").lower()

    # --- basic shapes ---
    if not isinstance(data.get("services"), list):
        return jsonify({"ok": False, "error": "Invalid services format"}), 400
    if not data["services"]:
        return jsonify({"ok": False, "error": "No services selected"}), 400
    if not isinstance(data.get("staff"), dict):
        return jsonify({"ok": False, "error": "Invalid staff format"}), 400

    # --- format checks ---
    if not EMAIL_RE.match(data["email"]):
        return jsonify({"ok": False, "error": "Please enter a valid email address"}), 400
    if not PHONE_RE.match(data["phone"]):
        return jsonify({"ok": False, "error": "Please enter a valid phone number"}), 400

    # --- deep validation (blocks temp domains & domains without MX) ---
    if is_disposable(data["email"]):
        return jsonify({"ok": False, "error": "Please use a real email address (temporary email providers are not accepted)."}), 400
    if not email_domain_has_mx(data["email"]):
        return jsonify({"ok": False, "error": "Please use a real email address (mail domain not found)."}), 400
    if not phone_valid_gb(data["phone"]):
        return jsonify({"ok": False, "error": "Please enter a valid UK phone number."}), 400

    # --- friendly limits ---
    if len(data["name"]) > 80:
        return jsonify({"ok": False, "error": "Name is too long"}), 400
    if data.get("notes") and len(data["notes"]) > 500:
        data["notes"] = data["notes"][:500]

    # --- strict date/time formats before parsing ---
    try:
        datetime.strptime(data["date"], "%Y-%m-%d")
        datetime.strptime(data["time"], "%H:%M")
    except Exception:
        return jsonify({"ok": False, "error": "Invalid date/time format"}), 400

    # 1) Build services array
    chosen, total_price, total_minutes = [], 0.0, 0
    seen_ids = set()
    for picked in data["services"]:
        svc_id = (picked.get("id") or "").strip()
        if not svc_id:
            continue
        if svc_id in seen_ids:
            continue
        seen_ids.add(svc_id)

        found = None
        for group in SERVICES.values():
            for s in group:
                if s["id"] == svc_id:
                    found = s
                    break
            if found:
                break
        if not found:
            return jsonify({"ok": False, "error": f"Unknown service: {svc_id}"}), 400
        chosen.append({
            "id": found["id"],
            "name": found["name"],
            "price": float(found["price"]),
            "duration": int(found["duration"]),
        })
        total_price += float(found["price"])
        total_minutes += int(found["duration"])
    if not chosen:
        return jsonify({"ok": False, "error": "No services selected"}), 400

    # 2) Convert to UTC and apply business hour rules
    LONDON = ZoneInfo("Europe/London") if ZoneInfo else timezone.utc
    try:
        start_local = datetime.fromisoformat(f"{data['date']}T{data['time']}:00")
        if start_local.tzinfo is None:
            start_local = start_local.replace(tzinfo=LONDON)
    except Exception:
        return jsonify({"ok": False, "error": "Invalid date/time"}), 400

    end_local = start_local + timedelta(minutes=total_minutes)

    # must be in the future (1 min grace)
    now_local = datetime.now(LONDON)
    if start_local <= now_local + timedelta(minutes=1):
        return jsonify({"ok": False, "error": "Please choose a future time"}), 400

    # Closed Sundays; Mon�Fri finish by 18:00; Sat finish by 17:00
    weekday = start_local.weekday()  # Mon=0 ... Sun=6
    if weekday == 6:
        return jsonify({"ok": False, "error": "We�re closed on Sundays."}), 400
    closing = start_local.replace(
        hour=18 if weekday < 5 else 17, minute=0, second=0, microsecond=0
    )
    if end_local > closing:
        return jsonify({"ok": False, "error": "Selected time exceeds our closing time."}), 400

    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)

    # 3) Staff selection and clash logic
    staff_raw = data.get("staff") or {}
    req_staff_id = (staff_raw.get("id") or "").strip().lower()
    if req_staff_id in ("", "any"):
        req_staff_id = None

    if req_staff_id and req_staff_id not in REAL_STAFF_IDS:
        return jsonify({"ok": False, "error": "Unknown staff"}), 400

    if req_staff_id:
        q = (supabase.table("bookings")
             .select("id,staff_id,start_at,end_at")
             .lt("start_at", end_utc.isoformat())
             .gt("end_at", start_utc.isoformat())
             .eq("staff_id", req_staff_id))
        res = q.execute()
        if len(res.data or []) > 0:
            return jsonify({"ok": False, "error": "This staff is already booked for that time."}), 409
        final_staff_id = req_staff_id
        final_staff_name = STAFF_BY_ID.get(final_staff_id, staff_raw.get("name") or "Staff")
    else:
        q = (supabase.table("bookings")
             .select("staff_id,start_at,end_at")
             .lt("start_at", end_utc.isoformat())
             .gt("end_at", start_utc.isoformat()))
        res = q.execute()
        busy = {row.get("staff_id") for row in (res.data or []) if row.get("staff_id")}
        free = [sid for sid in REAL_STAFF_IDS if sid not in busy]
        if not free:
            return jsonify({"ok": False, "error": "All staff are busy at that time."}), 409
        final_staff_id = free[0]
        final_staff_name = STAFF_BY_ID.get(final_staff_id, "Staff")

    # 4) Create unique identifiers
    booking_ref = uuid4().hex[:10].upper()
    cancel_token = uuid4().hex

    # --- NEW: verification toggle ---
    stripe_active = stripe_enabled()
    require_verify_env = (os.getenv("REQUIRE_EMAIL_VERIFICATION", "0").strip() == "1")
    if stripe_active and not require_verify_env:
        app.logger.debug("Stripe enabled; requiring verification before payment.")
    require_verify = require_verify_env or stripe_active
    verify_token = uuid4().hex if require_verify else None
    verify_exp_min = int(os.getenv("VERIFY_EXP_MIN", "30"))
    verify_expires_at = (datetime.now(timezone.utc) + timedelta(minutes=verify_exp_min)).isoformat() if require_verify else None

    if require_verify:
        status = STATUS_PENDING_VERIFICATION
    elif stripe_active:
        status = STATUS_PENDING_PAYMENT
    else:
        status = STATUS_CONFIRMED

    payment_status = PAYMENT_STATUS_PENDING if stripe_active else PAYMENT_STATUS_PAID

    # 5) Build payload
    payload = {
        "services_json": chosen,
        "staff_id": final_staff_id,
        "staff_name": final_staff_name,
        "date": data["date"],
        "time": data["time"],
        "name": data["name"],
        "phone": data["phone"],
        "email": data["email"],
        "notes": data.get("notes", ""),
        "total_price": total_price,
        "total_minutes": total_minutes,
        "start_at": start_utc.isoformat(),
        "end_at": end_utc.isoformat(),
        "booking_ref": booking_ref,
        "cancel_token": cancel_token,
        "status": status,
        "payment_status": payment_status,
        "stripe_payment_intent_id": None,
        "stripe_payment_intent_status": None,
        "payment_received_at": None,
        # NEW verification fields (only meaningful if require_verify)
        "verify_token": verify_token,
        "verify_expires_at": verify_expires_at,
    }

    # 6) Insert into Supabase
    try:
        insert_res = supabase.table("bookings").insert(payload).execute()
    except Exception as e:
        msg = getattr(e, "message", None) or getattr(e, "args", [None])[0] or str(e)
        return jsonify({"ok": False, "error": f"Supabase insert error: {msg}"}), 500

    inserted = None
    data_rows = getattr(insert_res, "data", None) if "insert_res" in locals() else None
    if isinstance(data_rows, list) and data_rows:
        inserted = data_rows[0]
    booking_id = inserted.get("id") if isinstance(inserted, dict) else None

    # 7) Email
    if require_verify:
        try:
            verify_link = f"{PUBLIC_BASE_URL}/verify?token={verify_token}" if PUBLIC_BASE_URL else ""
            send_verification_email(
                data["email"],
                verify_link,
                {"name": data["name"], "date": data["date"], "time": data["time"]},
            )
        except Exception as e:
            app.logger.error(f"? Verification email error: {e}")
        return jsonify({
            "ok": True,
            "status": STATUS_PENDING_VERIFICATION,
            "requires_payment": stripe_active,
            "booking_ref": booking_ref,
            "booking_id": booking_id,
            "message": f"Please confirm your booking via the email we sent to {data['email']}. The link expires in {verify_exp_min} minutes.",
        }), 200

    # (no verification) � immediate confirmation as before
    try:
        cancel_link = f"{PUBLIC_BASE_URL}/cancel?token={cancel_token}" if PUBLIC_BASE_URL else ""
        view_link   = f"{PUBLIC_BASE_URL}/view?ref={booking_ref}" if PUBLIC_BASE_URL else ""

        email_booking = {
            "name": data["name"],
            "date": data["date"],
            "time": data["time"],
            "staff_name": final_staff_name,
            "total_price": total_price,
            "total_minutes": total_minutes,
            "services": chosen,
            "booking_ref": booking_ref,
            "cancel_link": cancel_link,
            "view_link": view_link,
            "business_name": os.getenv("BUSINESS_NAME", "Beauty Booker"),
            "payment_summary": None,
        }
        send_booking_email(data["email"], email_booking)
    except Exception as e:
        app.logger.error(f"? Booking email error: {e}")

    # 8) Return success
    return jsonify({
        "ok": True,
        "status": "confirmed",
        "booking_ref": booking_ref,
        "staff_id": final_staff_id,
        "start_at": start_utc.isoformat()
    }), 200

# ---------------------------
# Admin login/logout (session-based)
# ---------------------------
@app.get(ap("/login"))
def admin_login():
    return render_template("admin_login.html")


@app.post(ap("/login"))
def admin_login_post():
    username = request.form.get("username","")
    password = request.form.get("password","")
    if login_admin(username, password):
        flash("Logged in.", "success")
        next_url = request.args.get("next") or url_for("admin_bookings_list")
        return redirect(next_url)
    flash("Invalid credentials.", "danger")
    return redirect(url_for("admin_login"))


@app.post(ap("/logout"))
def admin_logout():
    logout_admin()
    flash("Logged out.", "success")
    return redirect(url_for("admin_login"))

@app.context_processor
def inject_is_admin():
    return {"is_admin": is_admin()}

# ---------------------------
# Admin (CRUD) � uses Supabase REST
# ---------------------------

@app.get(ap("/bookings"))
@require_admin
def admin_bookings_list():
    rows = sb_select("bookings", params={"select":"*", "order":"id.desc"})
    # normalize for template
    bookings = []
    for r in rows:
        services = r.get("services_json") or []
        if isinstance(services, str):
            try: services = json.loads(services)
            except Exception: services = []
        for svc in services:
            try:
                svc["price"] = float(svc.get("price") or 0)
                svc["duration"] = int(svc.get("duration") or 0)
            except Exception:
                pass
        bookings.append({
            "id": r["id"],
            "services": services,
            "staff_id": r.get("staff_id"), "staff_name": r.get("staff_name"),
            "date": r.get("date"), "time": r.get("time"),
            "name": r.get("name"), "phone": r.get("phone"),
            "email": r.get("email"), "notes": r.get("notes") or "",
            "total_price": float(r.get("total_price") or 0),
            "total_minutes": int(r.get("total_minutes") or 0),
            "status": r.get("status"),
            "payment_status": r.get("payment_status"),
            "payment_received_at": r.get("payment_received_at"),
            "stripe_payment_intent_id": r.get("stripe_payment_intent_id"),
            "created_at": r.get("created_at"),
        })
    return render_template("admin_bookings.html", bookings=bookings)


@app.get(ap("/bookings.csv"))
@require_admin
def admin_bookings_csv():
    rows = sb_select("bookings", params={"select":"*", "order":"id.desc"})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id","date","time","client_name","phone","email","staff_id","staff_name",
                "services","notes","total_price","total_minutes","status","payment_status","payment_received_at","stripe_payment_intent_id","stripe_payment_intent_status","created_at"])
    for r in rows:
        services = r.get("services_json") or []
        if isinstance(services, str):
            try: services = json.loads(services)
            except Exception: services = []
        for svc in services:
            try:
                svc["price"] = float(svc.get("price") or 0)
                svc["duration"] = int(svc.get("duration") or 0)
            except Exception:
                pass
        try:
            svc_flat = "; ".join(f"{s['name']} (�{float(s['price']):.2f}, {int(s['duration'])}m)" for s in services)
        except Exception:
            svc_flat = json.dumps(services)
        w.writerow([
            r.get("id"), r.get("date"), r.get("time"),
            r.get("name"), r.get("phone"), r.get("email"),
            r.get("staff_id"), r.get("staff_name"),
            svc_flat, r.get("notes"),
            r.get("total_price"), r.get("total_minutes"),
            r.get("status"), r.get("payment_status"), r.get("payment_received_at"),
            r.get("stripe_payment_intent_id"), r.get("stripe_payment_intent_status"),
            r.get("created_at"),
        ])
    out = buf.getvalue()
    buf.close()
    return Response(out, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=bookings.csv"})

@app.get(ap("/bookings/new"))
@require_admin
def admin_bookings_new():
    flat_services = [s for items in SERVICES.values() for s in items]
    return render_template("admin_booking_form.html",
                           mode="create", booking=None, flat_services=flat_services)


@app.post(ap("/bookings"))
@require_admin
def admin_bookings_create():
    f = request.form
    svc_ids = f.getlist("svc")
    chosen, total_price, total_minutes = [], 0.0, 0
    for sid in svc_ids:
        for items in SERVICES.values():
            for s in items:
                if s["id"] == sid:
                    chosen.append({"id": s["id"], "name": s["name"],
                                   "price": float(s["price"]), "duration": int(s["duration"])})
                    total_price += float(s["price"]); total_minutes += int(s["duration"])
                    break

    row = {
        "services_json": chosen,
        "staff_id":  f.get("staff_id") or "any",
        "staff_name":f.get("staff_name") or "Any Available Staff",
        "date": f.get("date") or "",
        "time": f.get("time") or "",
        "name": f.get("name") or "",
        "phone": f.get("phone") or "",
        "email": f.get("email") or "",
        "notes": f.get("notes") or "",
        "total_price": total_price,
        "total_minutes": total_minutes,
        "status": STATUS_CONFIRMED,
        "payment_status": PAYMENT_STATUS_PAID,
        "payment_received_at": datetime.utcnow().isoformat(timespec="seconds")+"Z",
        "stripe_payment_intent_id": None,
        "stripe_payment_intent_status": None,
        "verify_token": None,
        "verify_expires_at": None,
        "created_at": datetime.utcnow().isoformat(timespec="seconds")+"Z",
    }
    sb_insert("bookings", row)
    flash("Booking created.", "success")
    return redirect(url_for("admin_bookings_list"))


@app.get(ap("/bookings/<int:bid>"))
@require_admin
def admin_bookings_view(bid):
    rows = sb_select("bookings", params={"select":"*", "id":"eq.%d" % bid})
    if not rows:
        return "Not found", 404
    r = rows[0]
    services = r.get("services_json") or []
    if isinstance(services, str):
        try: services = json.loads(services)
        except Exception: services = []
    for svc in services:
        try:
            svc["price"] = float(svc.get("price") or 0)
            svc["duration"] = int(svc.get("duration") or 0)
        except Exception:
            pass
    booking = {
        "id": r["id"], "services": services,
        "staff_id": r.get("staff_id"), "staff_name": r.get("staff_name"),
        "date": r.get("date"), "time": r.get("time"),
        "name": r.get("name"), "phone": r.get("phone"),
        "email": r.get("email"), "notes": r.get("notes") or "",
        "total_price": float(r.get("total_price") or 0),
        "total_minutes": int(r.get("total_minutes") or 0),
        "status": r.get("status"),
        "payment_status": r.get("payment_status"),
        "payment_received_at": r.get("payment_received_at"),
        "stripe_payment_intent_id": r.get("stripe_payment_intent_id"),
        "stripe_payment_intent_status": r.get("stripe_payment_intent_status"),
        "booking_ref": r.get("booking_ref"),
        "created_at": r.get("created_at"),
    }
    return render_template("admin_booking_view.html", booking=booking)


@app.get(ap("/bookings/<int:bid>/edit"))
@require_admin
def admin_bookings_edit(bid):
    rows = sb_select("bookings", params={"select":"*", "id":"eq.%d" % bid})
    if not rows:
        return "Not found", 404
    r = rows[0]
    services = r.get("services_json") or []
    if isinstance(services, str):
        try: services = json.loads(services)
        except Exception: services = []
    selected = {s.get("id") for s in services if isinstance(s, dict)}

    flat_services = []
    for items in SERVICES.values():
        for s in items:
            flat_services.append({**s, "checked": (s["id"] in selected)})

    booking = {
        "id": r["id"], "staff_id": r.get("staff_id") or "",
        "staff_name": r.get("staff_name") or "",
        "date": r.get("date") or "", "time": r.get("time") or "",
        "name": r.get("name") or "", "phone": r.get("phone") or "",
        "email": r.get("email") or "", "notes": r.get("notes") or "",
    }
    return render_template("admin_booking_form.html",
                           mode="edit", booking=booking, flat_services=flat_services)


@app.post(ap("/bookings/<int:bid>"))
@require_admin
def admin_bookings_update(bid):
    f = request.form
    svc_ids = f.getlist("svc")
    chosen, total_price, total_minutes = [], 0.0, 0
    for sid in svc_ids:
        for items in SERVICES.values():
            for s in items:
                if s["id"] == sid:
                    chosen.append({"id": s["id"], "name": s["name"],
                                   "price": float(s["price"]), "duration": int(s["duration"])})
                    total_price += float(s["price"]); total_minutes += int(s["duration"])
                    break

    values = {
        "services_json": chosen,
        "staff_id":  f.get("staff_id") or "any",
        "staff_name":f.get("staff_name") or "Any Available Staff",
        "date": f.get("date") or "",
        "time": f.get("time") or "",
        "name": f.get("name") or "",
        "phone": f.get("phone") or "",
        "email": f.get("email") or "",
        "notes": f.get("notes") or "",
        "total_price": total_price,
        "total_minutes": total_minutes,
    }

    

    sb_update("bookings", {"id":"eq.%d" % bid}, values)
    flash("Booking updated.", "success")
    return redirect(url_for("admin_bookings_list"))

@app.post(ap("/bookings/<int:bid>/delete"))
@require_admin
def admin_bookings_delete(bid):
    sb_delete("bookings", {"id":"eq.%d" % bid})
    flash("Booking deleted.", "success")
    return redirect(url_for("admin_bookings_list"))


from flask import abort
from datetime import datetime, timezone, timedelta

CANCEL_WINDOW_HOURS = 48  # business rule

@app.get("/cancel")
def cancel_start():
    """Landing page from email: show details + confirmation form."""
    token = (request.args.get("token") or "").strip()
    if not token:
        abort(400, "Missing token")

    res = supabase.table("bookings")\
        .select("id, name, email, staff_name, start_at, status, booking_ref")\
        .eq("cancel_token", token)\
        .limit(1).execute()

    row = (res.data or [None])[0]
    if not row:
        return render_template("cancel_result.html",
                               ok=False,
                               message="Invalid or expired link.")

    # If already canceled, show friendly message.
    if row["status"] == "canceled":
        return render_template("cancel_result.html",
                               ok=True,
                               message="This booking was already canceled.")

    # Compute how much time remains (for display + enforce in POST too)
    try:
        start_dt = datetime.fromisoformat(row["start_at"].replace("Z","+00:00"))
    except Exception:
        start_dt = None

    # Render confirm UI
    return render_template("cancel_confirm.html",
                           token=token,
                           booking=row,
                           start_dt=start_dt,
                           hours_required=CANCEL_WINDOW_HOURS)

@app.get("/robots.txt")
def robots():
    return app.send_static_file("robots.txt")

from flask import render_template_string


# ------------------------------------------------------
# /verify route (REPLACE your existing version with this)
# ------------------------------------------------------
from flask import request, render_template, render_template_string, url_for
from datetime import datetime, timezone, timedelta
import json


@app.get("/verify")
def verify_booking():
    token = (request.args.get("token") or "").strip()
    business_name = os.getenv("BUSINESS_NAME", "Beauty Booker")

    def verify_error(message: str, status: int = 400):
        booking = {"business_name": business_name}
        return render_template("verify_result.html", ok=False, message=message, booking=booking, start_dt=None), status

    if not token:
        return verify_error("Missing verification token.")

    now_iso = datetime.now(timezone.utc).isoformat()
    allowed_statuses = [STATUS_PENDING_VERIFICATION, "pending", STATUS_PENDING_PAYMENT]

    try:
        res = (
            supabase.table("bookings")
            .select(
                "id, name, email, date, time, staff_name, start_at, total_price, total_minutes, services_json, booking_ref, cancel_token, "
                "stripe_payment_intent_id, stripe_payment_intent_status, payment_status, status, verify_token"
            )
            .eq("verify_token", token)
            .in_("status", allowed_statuses)
            .gt("verify_expires_at", now_iso)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        app.logger.error(f"Supabase verify lookup failed: {exc}")
        return verify_error("Something went wrong. Please try again later.", status=500)

    row = (res.data or [None])[0]
    if not row:
        return verify_error("Invalid or expired verification link.")

    services = row.get("services_json") or []
    if isinstance(services, str):
        try:
            services = json.loads(services)
        except Exception:
            services = []
    for svc in services:
        try:
            svc["price"] = float(svc.get("price") or 0)
            svc["duration"] = int(svc.get("duration") or 0)
        except Exception:
            pass

    total_price = float(row.get("total_price") or 0)
    total_minutes = int(row.get("total_minutes") or 0)
    amount_minor = int(round(total_price * 100))
    stripe_active = stripe_ready and amount_minor > 0

    start_display = None
    try:
        start_val = row.get("start_at")
        if start_val:
            start_local = datetime.fromisoformat(start_val.replace("Z", "+00:00"))
            if ZoneInfo:
                start_local = start_local.astimezone(ZoneInfo("Europe/London"))
            start_display = start_local.strftime("%a %d %b %Y %H:%M")
    except Exception:
        start_display = None

    if not stripe_active:
        update_fields = {
            "status": STATUS_CONFIRMED,
            "verify_token": None,
            "verify_expires_at": None,
            "payment_status": PAYMENT_STATUS_PAID,
            "stripe_payment_intent_id": None,
            "stripe_payment_intent_status": None,
            "payment_received_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            supabase.table("bookings").update(update_fields).eq("id", row["id"]).execute()
        except Exception as exc:
            app.logger.error(f"Supabase verify update failed: {exc}")

        try:
            cancel_link = f"{PUBLIC_BASE_URL}/cancel?token={row['cancel_token']}" if PUBLIC_BASE_URL else ""
            view_link = f"{PUBLIC_BASE_URL}/view?ref={row['booking_ref']}" if PUBLIC_BASE_URL else ""
            send_booking_email(
                row["email"],
                {
                    "name": row["name"],
                    "date": row["date"],
                    "time": row["time"],
                    "staff_name": row.get("staff_name") or "Any Available Staff",
                    "total_price": total_price,
                    "total_minutes": total_minutes,
                    "services": services,
                    "booking_ref": row["booking_ref"],
                    "cancel_link": cancel_link,
                    "view_link": view_link,
                    "business_name": business_name,
                    "payment_summary": None,
                },
            )
        except Exception as exc:
            app.logger.error(f"Confirmation email after verify failed: {exc}")

        booking_info = {
            "name": row.get("name"),
            "staff_name": row.get("staff_name") or "Any Available Staff",
            "booking_ref": row.get("booking_ref"),
            "business_name": business_name,
        }
        return render_template("verify_result.html", ok=True, booking=booking_info, message=None, start_dt=start_display)

    if not stripe_ready:
        return verify_error("Payments are temporarily unavailable. Please contact the salon.", status=503)

    try:
        existing_id = row.get("stripe_payment_intent_id")
        if existing_id:
            intent = stripe.PaymentIntent.retrieve(existing_id)
            if intent.status in ("requires_payment_method", "requires_confirmation", "requires_action") and intent.amount != amount_minor:
                intent = stripe.PaymentIntent.modify(existing_id, amount=amount_minor)
                intent = stripe.PaymentIntent.retrieve(existing_id)
        else:
            intent = stripe.PaymentIntent.create(
                amount=amount_minor,
                currency=STRIPE_CURRENCY,
                receipt_email=row.get("email"),
                metadata={
                    "booking_id": str(row["id"]),
                    "booking_ref": row.get("booking_ref") or "",
                    "email": row.get("email") or "",
                },
                description=f"Salon booking {row['date']} {row['time']}",
                automatic_payment_methods={"enabled": True},
            )
    except Exception as exc:
        app.logger.error(f"Stripe intent error: {exc}")
        return verify_error("We couldn't prepare your payment. Please contact the salon.", status=500)

    payment_status_value = payment_status_from_intent(getattr(intent, "status", ""))

    update_fields = {
        "status": STATUS_PENDING_PAYMENT if payment_status_value != PAYMENT_STATUS_PAID else STATUS_CONFIRMED,
        "payment_status": payment_status_value,
        "stripe_payment_intent_id": intent.id,
        "stripe_payment_intent_status": intent.status,
        "verify_expires_at": (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(),
    }
    if payment_status_value == PAYMENT_STATUS_PAID:
        update_fields["payment_received_at"] = datetime.now(timezone.utc).isoformat()
        update_fields["verify_token"] = None

    try:
        supabase.table("bookings").update(update_fields).eq("id", row["id"]).execute()
    except Exception as exc:
        app.logger.error(f"Supabase payment update failed: {exc}")

    row.update(update_fields)

    if payment_status_value == PAYMENT_STATUS_PAID:
        payment_summary = payment_summary_from_intent(intent, total_price)
        try:
            cancel_link = f"{PUBLIC_BASE_URL}/cancel?token={row['cancel_token']}" if PUBLIC_BASE_URL else ""
            view_link = f"{PUBLIC_BASE_URL}/view?ref={row['booking_ref']}" if PUBLIC_BASE_URL else ""
            send_booking_email(
                row["email"],
                {
                    "name": row["name"],
                    "date": row["date"],
                    "time": row["time"],
                    "staff_name": row.get("staff_name") or "Any Available Staff",
                    "total_price": total_price,
                    "total_minutes": total_minutes,
                    "services": services,
                    "booking_ref": row["booking_ref"],
                    "cancel_link": cancel_link,
                    "view_link": view_link,
                    "business_name": business_name,
                    "payment_summary": payment_summary,
                },
            )
        except Exception as exc:
            app.logger.error(f"Confirmation email after payment verify failed: {exc}")

        booking_info = {
            "name": row.get("name"),
            "staff_name": row.get("staff_name") or "Any Available Staff",
            "booking_ref": row.get("booking_ref"),
            "business_name": business_name,
            "payment_summary": payment_summary,
        }
        return render_template("verify_result.html", ok=True, booking=booking_info, message=None, start_dt=start_display)

    payment_booking = {
        "id": row["id"],
        "name": row.get("name"),
        "email": row.get("email"),
        "date": row.get("date"),
        "time": row.get("time"),
        "staff_name": row.get("staff_name") or "Any Available Staff",
        "total_price": total_price,
        "total_minutes": total_minutes,
        "services": services,
        "booking_ref": row.get("booking_ref"),
        "payment_status": payment_status_value,
    }

    return render_template(
        "payment.html",
        booking=payment_booking,
        publishable_key=STRIPE_PUBLISHABLE_KEY,
        client_secret=intent.client_secret,
        intent_id=intent.id,
        intent_status=intent.status,
        payment_status=payment_status_value,
        amount_minor=amount_minor,
        currency=STRIPE_CURRENCY.upper(),
        verify_token=token,
    )


@app.get("/payment/success")
def payment_success():
    booking_id = request.args.get("booking", type=int)
    intent_id = (request.args.get("pi") or "").strip()

    def error(message: str, status: int = 400):
        return render_template("payment_success.html", error=message, booking={}), status

    if not booking_id:
        return error("Missing booking reference.")

    try:
        rows = sb_select("bookings", {"select": "*", "id": f"eq.{booking_id}"})
    except Exception as exc:
        app.logger.error(f"Supabase success lookup failed: {exc}")
        return error("We couldn't look up that booking. Please contact the salon.", status=500)

    row = rows[0] if rows else None
    if not row:
        return error("We couldn't find that booking.")

    stored_intent_id = (row.get("stripe_payment_intent_id") or "").strip()
    if intent_id and stored_intent_id and stored_intent_id != intent_id:
        return error("That payment reference doesn't match the booking.")

    services = row.get("services_json") or []
    if isinstance(services, str):
        try:
            services = json.loads(services)
        except Exception:
            services = []
    for svc in services:
        try:
            svc["price"] = float(svc.get("price") or 0)
            svc["duration"] = int(svc.get("duration") or 0)
        except Exception:
            pass

    payment_summary = None
    if stripe_enabled() and stored_intent_id:
        try:
            intent = stripe.PaymentIntent.retrieve(
                stored_intent_id,
                expand=["charges.data.payment_method_details"],
            )
        except Exception as exc:
            app.logger.warning(f"Stripe retrieve intent for success page failed: {exc}")
            intent = None
        payment_summary = payment_summary_from_intent(
            intent or {"id": stored_intent_id, "currency": STRIPE_CURRENCY, "amount": float(row.get("total_price") or 0) * 100},
            float(row.get("total_price") or 0),
        )
    elif stored_intent_id:
        payment_summary = payment_summary_from_intent(
            {"id": stored_intent_id, "currency": STRIPE_CURRENCY, "amount": float(row.get("total_price") or 0) * 100},
            float(row.get("total_price") or 0),
        )

    total_price = float(row.get("total_price") or 0)
    total_minutes = int(row.get("total_minutes") or 0)

    booking_context = {
        "id": row.get("id"),
        "name": row.get("name"),
        "email": row.get("email"),
        "date": row.get("date"),
        "time": row.get("time"),
        "staff_name": row.get("staff_name") or "Any Available Staff",
        "total_price": total_price,
        "total_minutes": total_minutes,
        "services": services,
        "booking_ref": row.get("booking_ref"),
        "payment_status": row.get("payment_status"),
        "cancel_link": f"{PUBLIC_BASE_URL}/cancel?token={row['cancel_token']}" if PUBLIC_BASE_URL and row.get("cancel_token") else "",
        "payment_summary": payment_summary,
    }

    return render_template("payment_success.html", booking=booking_context, error=None)


@app.post("/stripe/webhook")
def stripe_webhook():
    if not stripe_enabled():
        app.logger.warning("Stripe webhook received but Stripe is not configured.")
        return "", 400

    payload = request.get_data(as_text=True)
    sig_header = request.headers.get("Stripe-Signature", "")

    try:
        if STRIPE_WEBHOOK_SECRET:
            event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
        else:
            event = stripe.Event.construct_from(json.loads(payload), stripe.api_key)
    except ValueError as exc:
        app.logger.warning(f"Stripe webhook payload error: {exc}")
        return "", 400
    except Exception as exc:
        sig_cls = SignatureVerificationError
        if sig_cls and isinstance(exc, sig_cls):
            app.logger.warning(f"Stripe webhook signature verification failed: {exc}")
            return "", 400
        if stripe and hasattr(stripe, "error") and hasattr(stripe.error, "SignatureVerificationError"):
            if isinstance(exc, stripe.error.SignatureVerificationError):  # type: ignore[attr-defined]
                app.logger.warning(f"Stripe webhook signature verification failed: {exc}")
                return "", 400
        raise

    event_type = event.get("type")
    data_object = event.get("data", {}).get("object", {})

    def update_booking_from_intent(intent_obj, payment_status_value, status_override=None, send_email=False):
        pi_id = intent_obj.get("id")
        if not pi_id:
            return
        try:
            rows = sb_select("bookings", {
                "select": "*",
                "stripe_payment_intent_id": f"eq.{pi_id}"
            })
        except Exception as exc:
            app.logger.error(f"Stripe webhook lookup failed for {pi_id}: {exc}")
            return
        if not rows:
            app.logger.warning(f"Stripe webhook could not find booking for intent {pi_id}")
            return

        booking = rows[0]
        values = {
            "payment_status": payment_status_value,
            "stripe_payment_intent_status": intent_obj.get("status"),
        }
        if status_override:
            values["status"] = status_override
        if payment_status_value == PAYMENT_STATUS_PAID:
            values.setdefault("payment_received_at", datetime.now(timezone.utc).isoformat())
            values["verify_token"] = None
            values["verify_expires_at"] = None
        if payment_status_value == PAYMENT_STATUS_FAILED and booking.get("status") == STATUS_PENDING_PAYMENT:
            values.setdefault("verify_expires_at", (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat())
        if payment_status_value == PAYMENT_STATUS_REFUNDED:
            values.setdefault("payment_received_at", booking.get("payment_received_at"))

        try:
            sb_update("bookings", {"stripe_payment_intent_id": f"eq.{pi_id}"}, values)
        except Exception as exc:
            app.logger.error(f"Stripe webhook update failed for {pi_id}: {exc}")
            return

        if send_email:
            # --- build email data safely ---
            services = booking.get("services_json")
            if services is None:
                services = []
            if isinstance(services, str):
                try:
                    services = json.loads(services)
                except Exception:
                    services = []

            for svc in services:
                try:
                    svc["price"] = float(svc.get("price") or 0)
                    svc["duration"] = int(svc.get("duration") or 0)
                except Exception:
                    pass

            cancel_link = f"{PUBLIC_BASE_URL}/cancel?token={booking['cancel_token']}" if PUBLIC_BASE_URL else ""
            view_link   = f"{PUBLIC_BASE_URL}/view?ref={booking['booking_ref']}"       if PUBLIC_BASE_URL else ""

            # --- send email with proper try/except pairing ---
            try:
                send_booking_email(
                    booking["email"],
                    {
                        "name": booking["name"],
                        "date": booking["date"],
                        "time": booking["time"],
                        "staff_name": booking.get("staff_name") or "Any Available Staff",
                        "total_price": float(booking.get("total_price") or 0),
                        "total_minutes": int(booking.get("total_minutes") or 0),
                        "services": services,
                        "booking_ref": booking["booking_ref"],
                        "cancel_link": cancel_link,
                        "view_link": view_link,
                        "business_name": os.getenv("BUSINESS_NAME", "Beauty Booker"),
                        "payment_summary": payment_summary_from_intent(
                            intent_obj,
                            float(booking.get("total_price") or 0)
                        ),
                    },
                )
            except Exception as exc:
                app.logger.error(f"? Booking email after webhook failed: {exc}")

    if event_type == "payment_intent.succeeded":
        update_booking_from_intent(data_object, PAYMENT_STATUS_PAID, STATUS_CONFIRMED, send_email=True)
    elif event_type in ("payment_intent.payment_failed", "payment_intent.canceled"):
        update_booking_from_intent(data_object, PAYMENT_STATUS_FAILED, STATUS_PAYMENT_FAILED)
    elif event_type == "payment_intent.processing":
        update_booking_from_intent(data_object, PAYMENT_STATUS_PROCESSING)
    elif event_type == "charge.refunded":
        intent_id = data_object.get("payment_intent")
        if intent_id:
            try:
                intent = stripe.PaymentIntent.retrieve(intent_id)
            except Exception as exc:
                app.logger.error(f"Stripe webhook refund lookup failed: {exc}")
            else:
                update_booking_from_intent(intent, PAYMENT_STATUS_REFUNDED)
    else:
        app.logger.debug(f"Unhandled Stripe event type: {event_type}")

    return jsonify({"received": True})


@app.post("/cancel")
def cancel_confirm():
    """Handles the actual cancellation after user confirms."""
    token = (request.form.get("token") or "").strip()
    reason = (request.form.get("reason") or "").strip()

    if not token:
        abort(400, "Missing token")

    res = (supabase.table("bookings")
           .select("id, status, start_at, staff_name, name, email, booking_ref, total_price, payment_status, stripe_payment_intent_id, stripe_payment_intent_status")
           .eq("cancel_token", token)
           .limit(1)
           .execute())
    row = (res.data or [None])[0]
    if not row:
        return render_template("cancel_result.html", ok=False, message="Invalid or expired link.")

    if row["status"] == "canceled":
        return render_template("cancel_result.html", ok=True, message="This booking was already canceled.")

    try:
        start_dt = datetime.fromisoformat(row["start_at"].replace("Z", "+00:00"))
    except Exception:
        start_dt = None

    now_utc = datetime.now(timezone.utc)
    if start_dt and start_dt - now_utc < timedelta(hours=CANCEL_WINDOW_HOURS):
        return render_template(
            "cancel_result.html",
            ok=False,
            message=f"Our policy requires {CANCEL_WINDOW_HOURS} hours' notice. "
                    "Please contact the salon to make changes."
        )

    refunded = False
    refund = None
    refund_amount = float(row.get("total_price") or 0)
    refund_currency = (STRIPE_CURRENCY or "gbp").upper()

    if (stripe_enabled()
            and row.get("stripe_payment_intent_id")
            and row.get("payment_status") in (PAYMENT_STATUS_PAID, PAYMENT_STATUS_PROCESSING)):
        try:
            refund = stripe.Refund.create(
                payment_intent=row["stripe_payment_intent_id"],
                reason="requested_by_customer",
            )
            refunded = True
            refund_amount = (refund.get("amount") or int(refund_amount * 100)) / 100.0
            refund_currency = (refund.get("currency") or STRIPE_CURRENCY or "gbp").upper()
        except Exception as exc:
            app.logger.error(f"Stripe refund failed: {exc}")
            return render_template(
                "cancel_result.html",
                ok=False,
                message="We could not process the refund automatically. Please contact the salon so we can help.",
            )

    update_values = {
        "status": STATUS_CANCELED,
        "canceled_at": datetime.now(timezone.utc).isoformat(),
        "cancel_reason": reason or None,
    }
    if refunded:
        update_values.update({
            "payment_status": PAYMENT_STATUS_REFUNDED,
            "stripe_payment_intent_status": "refunded",
        })

    supabase.table("bookings").update(update_values).eq("id", row["id"]).execute()

    try:
        start_local = datetime.fromisoformat(row["start_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London"))
        when_str = start_local.strftime("%a %d %b %Y %H:%M")
        send_cancellation_email(
            to_email=row["email"],
            booking={
                "name": row["name"],
                "booking_ref": row["booking_ref"],
                "staff_name": row.get("staff_name") or "",
                "when_str": when_str,
                "refunded": refunded,
                "refund_amount": refund_amount,
                "refund_currency": refund_currency,
                "refund_id": refund.id if refund else None,
                "payment_intent_id": row.get("stripe_payment_intent_id"),
            },
        )
    except Exception as e:
        app.logger.warning(f"Cancel email failed: {e}")

    success_message = "Your booking has been canceled. We hope to see you again soon!"
    if refunded:
        success_message = (
            f"Your booking has been canceled and a refund of {refund_currency} {refund_amount:.2f} "
            "has been issued. It may take a few days to show on your statement."
        )

    return render_template(
        "cancel_result.html",
        ok=True,
        message=success_message
    )



# ---------------------------
# Run
# ---------------------------
# ---------------------------
# Rate limiting (safe, auto)
# ---------------------------


# Create limiter once
try:
    limiter
except NameError:
    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        storage_uri="memory://",  # fine for local/dev; use Redis in prod
    )

BOOKING_RATE = os.getenv("BOOKING_RATE", "5 per minute")
CANCEL_RATE  = os.getenv("CANCEL_RATE",  "3 per minute")
ADMIN_RATE   = os.getenv("ADMIN_RATE",   "30 per minute")

def _limit_if_exists(endpoint: str, limit: str):
    """Attach a limiter to a view if it exists; otherwise log and skip."""
    fn = app.view_functions.get(endpoint)
    if fn:
        limiter.limit(limit)(fn)
    else:
        app.logger.warning(f"[rate-limit] Skipped; endpoint not found: {endpoint}")

# Attach to specific endpoints (won't KeyError even if names differ)
_limit_if_exists("api_bookings", BOOKING_RATE)
_limit_if_exists("cancel_confirm", CANCEL_RATE)

# Auto-attach to all /admin/* routes
for rule in app.url_map.iter_rules():
    if rule.rule.startswith("/admin/"):
        view = app.view_functions.get(rule.endpoint)
        if view:
            limiter.limit(ADMIN_RATE)(view)

if __name__ == "__main__":
    # sanity check env
    if not SUPABASE_URL or not (SERVICE_KEY or ANON_KEY):
        print("?  Missing SUPABASE_URL or keys in .env")

    # Debug only if NOT production
    app.run(debug=not IS_PROD)

