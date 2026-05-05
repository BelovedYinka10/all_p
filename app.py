import os
import re
import json
from datetime import datetime
import requests
from dotenv import load_dotenv
from flask import Flask, request, jsonify

from create_hash import create_hash
from token_utils import get_vas_access_token

load_dotenv()
app = Flask(__name__)

# -------------------------
# CONFIG
# -------------------------
VAS_PRESENTMENT_URL = os.getenv("VAS_PRESENTMENT_URL")

META_ACCESS_TOKEN = os.getenv("META_ACCESS_TOKEN")
META_PHONE_NUMBER_ID = os.getenv("META_PHONE_NUMBER_ID")
META_VERIFY_TOKEN = os.getenv("META_VERIFY_TOKEN", "billpayment123")
META_API_VERSION = "v25.0"

MSISDN = "2348033502171"

# -------------------------
# FLUTTERWAVE CONFIG
# -------------------------
FLW_SECRET_KEY = os.getenv("FLW_SECRET_KEY")
FLW_WEBHOOK_SECRET = os.getenv("FLW_WEBHOOK_SECRET")
FLW_BASE_URL = "https://api.flutterwave.com/v3"

# -------------------------
# SQLITE - Card Token & Virtual Account Storage
# -------------------------
import sqlite3
import uuid

DB_PATH = "vas_payments.db"

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS card_tokens (
            phone TEXT PRIMARY KEY,
            token TEXT NOT NULL,
            last4 TEXT,
            email TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS virtual_accounts (
            phone TEXT PRIMARY KEY,
            account_number TEXT NOT NULL,
            bank_name TEXT,
            account_name TEXT,
            reference TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()

init_db()

def save_card_token(phone, token, last4, email):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        INSERT OR REPLACE INTO card_tokens (phone, token, last4, email)
        VALUES (?, ?, ?, ?)
    """, (phone, token, last4, email))
    conn.commit()
    conn.close()

def get_card_token(phone):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT token, last4, email FROM card_tokens WHERE phone=?", (phone,)
    ).fetchone()
    conn.close()
    return {"token": row[0], "last4": row[1], "email": row[2]} if row else None

def save_virtual_account(phone, account_number, bank_name, account_name, reference):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        INSERT OR REPLACE INTO virtual_accounts
        (phone, account_number, bank_name, account_name, reference)
        VALUES (?, ?, ?, ?, ?)
    """, (phone, account_number, bank_name, account_name, reference))
    conn.commit()
    conn.close()

def get_virtual_account(phone):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT account_number, bank_name, account_name, reference FROM virtual_accounts WHERE phone=?",
        (phone,)
    ).fetchone()
    conn.close()
    return {"account_number": row[0], "bank_name": row[1], "account_name": row[2], "reference": row[3]} if row else None

# -------------------------
# SESSION MEMORY
# -------------------------
SESSION_STATE = {}

# -------------------------
# KEYWORD SETS (replaces Dialogflow)
# -------------------------
GREETING_WORDS = {
    "hi", "hello", "hey", "start", "menu", "help", "hii", "helo",
    "howdy", "yo", "hy", "hai", "begin", "home", "good morning",
    "good afternoon", "good evening", "morning", "afternoon", "evening",
    "welcome", "ok", "okay", "go"
}

PAYMENT_KEYWORDS = {
    "pay", "bill", "bills", "payment", "electricity", "water", "cable",
    "tv", "recharge", "airtime", "data", "dstv", "gotv", "prepaid",
    "postpaid", "meter", "utility", "utilities", "buy", "purchase",
    "top up", "topup", "fund"
}

BACK_KEYWORDS = {
    "back", "go back", "start over", "restart", "main menu",
    "menu", "home", "reset", "categories", "category"
}

TRY_AGAIN_KEYWORDS = {"try again", "retry", "again"}


def detect_intent(msg: str) -> str:
    msg_lower = msg.lower().strip()
    if msg_lower in TRY_AGAIN_KEYWORDS:
        return "try_again"
    if msg_lower in BACK_KEYWORDS or any(k in msg_lower for k in BACK_KEYWORDS):
        return "go_back"
    if msg_lower in GREETING_WORDS or any(msg_lower.startswith(g) for g in ("hi ", "hello ", "hey ")):
        return "greeting"
    if any(k in msg_lower for k in PAYMENT_KEYWORDS):
        return "pay_bills"
    return "unknown"


# -------------------------
# META API HELPERS
# -------------------------
def _api_post(payload: dict):
    url = f"https://graph.facebook.com/{META_API_VERSION}/{META_PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {META_ACCESS_TOKEN}",
        "Content-Type": "application/json"
    }
    r = requests.post(url, headers=headers, json=payload, timeout=15)
    r.raise_for_status()
    return r.json()


def send_text(to: str, text: str):
    try:
        return _api_post({
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": text}
        })
    except Exception as e:
        print(f"❌ Text failed: {e}")


def send_buttons(to: str, body: str, buttons: list, header: str = None, footer: str = None):
    interactive = {
        "type": "button",
        "body": {"text": body},
        "action": {
            "buttons": [
                {"type": "reply", "reply": {"id": b["id"], "title": b["title"]}}
                for b in buttons[:3]
            ]
        }
    }
    if header:
        interactive["header"] = {"type": "text", "text": header}
    if footer:
        interactive["footer"] = {"text": footer}
    try:
        return _api_post({
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": interactive
        })
    except Exception as e:
        print(f"❌ Buttons failed: {e}")
        send_text(to, body)


def send_list(to: str, body: str, btn_label: str, sections: list,
              header: str = None, footer: str = None):
    interactive = {
        "type": "list",
        "body": {"text": body},
        "action": {"button": btn_label, "sections": sections}
    }
    if header:
        interactive["header"] = {"type": "text", "text": header}
    if footer:
        interactive["footer"] = {"text": footer}
    try:
        return _api_post({
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": interactive
        })
    except Exception as e:
        print(f"❌ List failed: {e}")
        lines = [body]
        for s in sections:
            for row in s.get("rows", []):
                lines.append(f"• {row['title']}")
        send_text(to, "\n".join(lines))


def mark_read(message_id: str):
    try:
        _api_post({"messaging_product": "whatsapp", "status": "read", "message_id": message_id})
    except Exception:
        pass


# -------------------------
# UI SENDERS
# -------------------------
def get_greeting():
    h = datetime.now().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"


def send_main_menu(to: str):
    send_buttons(
        to,
        header="🏦 VAS Bill Payment",
        body=f"{get_greeting()}! 👋\n\nWelcome to *VAS Bill Payment*.\nHow can I help you today?",
        buttons=[
            {"id": "pay_bills",       "title": "💡 Pay Bills"},
            {"id": "check_status",    "title": "📋 My Transactions"},
            {"id": "contact_support", "title": "🆘 Help & Support"},
        ],
        footer="Secure payments powered by VAS"
    )


def send_categories(to: str, categories: list, page: int = 0):
    """Send categories with Next/Back pagination (10 per page)"""
    page_size = 10
    total_pages = (len(categories) + page_size - 1) // page_size
    page = max(0, min(page, total_pages - 1))  # clamp page

    start = page * page_size
    group = categories[start:start + page_size]

    rows = [
        {
            "id": f"cat_{c.get('id')}",
            "title": str(c.get("desc", ""))[:24],
        }
        for c in group
    ]

    send_list(
        to,
        header="🧾 Bill Categories",
        body=f"Page {page+1} of {total_pages} ({len(categories)} categories total):\n\nSelect a category or use Next/Back to browse:",
        btn_label="View Categories",
        sections=[{"title": f"Categories (Page {page+1})", "rows": rows}],
        footer="Use buttons below to navigate pages" if total_pages > 1 else "Tap any item to select"
    )

    # Show navigation buttons if more than one page
    if total_pages > 1:
        buttons = []
        if page > 0:
            buttons.append({"id": f"cat_page_{page-1}", "title": "⬅️ Previous Page"})
        if page < total_pages - 1:
            buttons.append({"id": f"cat_page_{page+1}", "title": "➡️ Next Page"})
        buttons.append({"id": "main_menu", "title": "🏠 Main Menu"})

        send_buttons(
            to,
            body=f"📄 Page {page+1}/{total_pages} — Navigate categories:",
            buttons=buttons[:3]
        )


def send_billers(to: str, billers: list, cat_name: str = ""):
    rows = [{"id": f"biller_{i}", "title": str(b.get("name", ""))[:24]}
            for i, b in enumerate(billers[:10], 1)]
    send_list(
        to,
        header="🏢 Select Biller",
        body=f"You selected *{cat_name}*.\n\nChoose your biller:",
        btn_label="View Billers",
        sections=[{"title": "Available Billers", "rows": rows}],
        footer="Tap to select"
    )


def send_confirm(to: str, summary: str):
    send_buttons(
        to,
        header="💳 Confirm Payment",
        body=summary,
        buttons=[
            {"id": "confirm_yes", "title": "✅ YES - Pay Now"},
            {"id": "confirm_no",  "title": "❌ NO - Cancel"},
        ],
        footer="⚠️ This action cannot be undone"
    )


# -------------------------
# VAS API
# -------------------------
def post_presentment(payload: dict):
    headers = {
        "X-Hash-Signature": create_hash(payload),
        "Authorization": f"Bearer {get_vas_access_token()}",
        "Content-Type": "application/json",
    }
    r = requests.post(VAS_PRESENTMENT_URL, headers=headers, json=payload, timeout=15)
    r.raise_for_status()
    return r.json()


def get_categories():
    try:
        data = post_presentment({"id": "001", "msisdn": MSISDN, "country_code": "NGA"})
        return data.get("Response", {}).get("categories", [])
    except Exception as e:
        print(f"❌ Categories: {e}")
        return None


def get_billers(cat_id):
    try:
        data = post_presentment({
            "id": "002", "msisdn": MSISDN, "country_code": "NGA",
            "category_id": str(cat_id), "client_id": "sbf"
        })
        return data.get("Response", {}).get("billers", [])
    except Exception as e:
        print(f"❌ Billers: {e}")
        return None


def get_biller_fields(biller_id):
    try:
        data = post_presentment({"id": "003", "msisdn": MSISDN, "biller_id": biller_id})
        resp = data.get("Response", [])
        if not resp:
            return None, None
        return resp[0].get("fields", []), resp[0].get("productList", [])
    except Exception as e:
        print(f"❌ Fields: {e}")
        return None, None


def required_fields(fields: list):
    return [f for f in fields if str(f.get("val", "")).strip() == "1"]


def build_req(state: dict):
    biller_id = state["selected_biller"]["id"]
    item_id = (state.get("product_list") or [{}])[0].get("id", "")
    req = {"BILLER_ID": biller_id, "item_id": item_id, **(state.get("field_inputs") or {})}
    if any(f.get("FieldId") == "CUSTOMER_MOBILE" for f in (state.get("biller_fields") or [])):
        req.setdefault("CUSTOMER_MOBILE", MSISDN)
    return req


def validate(state: dict):
    try:
        data = post_presentment({"id": "004", "msisdn": MSISDN, "req": str(build_req(state))})
        return True, data
    except Exception as e:
        print(f"❌ Validate: {e}")
        return False, None


def pay(state: dict):
    try:
        data = post_presentment({"id": "005", "msisdn": MSISDN, "req": str(build_req(state))})
        return True, data
    except Exception as e:
        print(f"❌ Pay: {e}")
        return False, None


# -------------------------
# STATE HANDLERS
# -------------------------
def do_pay_bills(to: str, state: dict):
    cats = get_categories()
    if not cats:
        state["last_action"] = "categories"
        send_text(to, "⚠️ Unable to load categories. Reply *try again* to retry.")
        return
    state.clear()
    state["last_action"] = "categories"
    state["categories"] = cats
    state["cat_page"] = 0
    send_categories(to, cats, page=0)


def do_select_category(to: str, cat_id_str: str, state: dict):
    print(f"🔍 Selecting category ID: '{cat_id_str}'")
    try:
        cat_id = int(cat_id_str)
    except ValueError:
        send_text(to, "Please select a valid category from the list.")
        return

    cats = state.get("categories", [])
    print(f"🔍 Categories in state: {[c.get('id') for c in cats]}")
    selected = next((c for c in cats if int(c.get("id")) == cat_id), None)
    if not selected:
        send_text(to, "Invalid selection. Please choose from the list.")
        return

    billers = get_billers(cat_id)
    if not billers:
        state["last_action"] = "billers"
        state["last_category"] = cat_id
        send_text(to, "⚠️ Unable to load billers. Reply *try again* to retry.")
        return

    state["last_action"] = "billers"
    state["last_category"] = cat_id
    state["selected_cat_name"] = selected.get("desc", "")
    state["billers"] = billers
    send_billers(to, billers, selected.get("desc", ""))


def do_select_biller(to: str, idx_str: str, state: dict):
    try:
        idx = int(idx_str)
    except ValueError:
        send_text(to, "Please select a valid biller from the list.")
        return

    billers = state.get("billers", [])
    if not billers or idx < 1 or idx > len(billers):
        send_text(to, "Invalid selection. Please choose from the list.")
        return

    chosen = billers[idx - 1]
    biller_id = chosen.get("id")
    fields, products = get_biller_fields(biller_id)

    if not fields:
        state["last_action"] = "biller_fields"
        state["last_biller_id"] = biller_id
        send_text(to, f"⚠️ Couldn't load fields for *{chosen.get('name')}*.\nReply *try again* to retry.")
        return

    req_fields = required_fields(fields)
    if not req_fields:
        send_text(to, f"*{chosen.get('name')}* has no required fields. Please choose another biller.")
        return

    state.update({
        "last_action": "biller_fields",
        "last_biller_id": biller_id,
        "selected_biller": chosen,
        "biller_fields": fields,
        "product_list": products,
        "required_fields": req_fields,
        "field_index": 0,
        "field_inputs": {}
    })

    first = req_fields[0]
    send_text(to, f"✅ You selected: *{chosen.get('name')}*\n\n"
                  f"Please enter your *{first.get('FieldName', first.get('FieldId'))}*:")


def do_field_input(to: str, msg: str, state: dict):
    req_fields = state.get("required_fields") or []
    idx = int(state.get("field_index") or 0)
    inputs = state.get("field_inputs") or {}

    if not req_fields:
        send_text(to, "Something went wrong. Say 'pay bills' to start again.")
        return

    fld = req_fields[idx]
    inputs[fld.get("FieldId")] = msg.strip()
    state["field_inputs"] = inputs

    # More fields?
    if idx + 1 < len(req_fields):
        state["field_index"] = idx + 1
        nxt = req_fields[idx + 1]
        send_text(to, f"Thanks! Now enter your *{nxt.get('FieldName', nxt.get('FieldId'))}*:")
        return

    # All done — validate
    send_text(to, "⏳ Validating your details...")
    ok, data = validate(state)

    if not ok or not data:
        state["field_index"] = 0
        state["field_inputs"] = {}
        first = req_fields[0]
        send_text(to, f"❌ Validation failed. Let's try again.\n\n"
                      f"Enter your *{first.get('FieldName', first.get('FieldId'))}*:")
        return

    state["last_action"] = "validate"
    state["validation_response"] = data

    resp = data.get("Response", {})
    if isinstance(resp, str):
        try:
            resp = json.loads(resp)
        except Exception:
            resp = {}

    biller = state.get("selected_biller", {}).get("name", "")
    cname = resp.get("customerName") or resp.get("name") or ""
    amount = resp.get("amount") or resp.get("Amount") or ""

    lines = ["✅ *Validation Successful!*\n"]
    if biller:  lines.append(f"🏢 Biller: *{biller}*")
    if cname:   lines.append(f"👤 Customer: *{cname}*")
    if amount:  lines.append(f"💰 Amount: *{amount}*")
    for f in req_fields:
        v = inputs.get(f.get("FieldId"), "")
        if v:
            lines.append(f"📋 {f.get('FieldName', f.get('FieldId'))}: {v}")

    send_confirm(to, "\n".join(lines))


def do_payment(to: str, confirmed: bool, state: dict):
    """Handle payment confirmation — show payment method options with descriptions"""
    if not confirmed:
        state.clear()
        send_text(to, "\u274c Payment cancelled.")
        send_main_menu(to)
        return

    # Get amount from validation or ask user
    resp = state.get("validation_response", {}).get("Response", {})
    if isinstance(resp, str):
        try:
            resp = json.loads(resp)
        except Exception:
            resp = {}

    amount = resp.get("amount") or resp.get("Amount") or state.get("amount")

    if not amount:
        state["last_action"] = "awaiting_amount"
        send_text(to, "\U0001f4b0 Please enter the amount you want to pay (in Naira):\n\nExample: 5000")
        return

    state["amount"] = str(amount)
    state["last_action"] = "awaiting_payment_method"

    # Check if user has saved card or virtual account
    saved_card = get_card_token(to)
    saved_va = get_virtual_account(to)

    # ── Send descriptions first as plain text ──────────────
    desc_lines = [
        f"\U0001f4b3 *Payment Options for \u20a6{amount}*",
        "",
        "Please choose how you want to pay:\n",
    ]

    if saved_card:
        desc_lines.append(f"1\ufe0f\u20e3 *Saved Card (...{saved_card['last4']})*")
        desc_lines.append("   Your previously saved card. Instant charge — no link needed!\n")

    desc_lines.append("2\ufe0f\u20e3 *Pay with Card*")
    desc_lines.append("   Enter your debit/credit card details securely on Flutterwave. Your card will be saved for faster future payments.\n")

    desc_lines.append("3\ufe0f\u20e3 *Bank Transfer*")
    desc_lines.append("   A unique account number is generated for this transaction. Transfer the exact amount from any bank app. Expires in 1 hour.\n")

    desc_lines.append("4\ufe0f\u20e3 *USSD*")
    desc_lines.append("   Dial a short code on your phone to pay directly from your bank account. Works without internet!\n")

    if saved_va:
        desc_lines.append(f"5\ufe0f\u20e3 *My Virtual Account ({saved_va['bank_name']})*")
        desc_lines.append("   Your permanent dedicated account number. Transfer anytime — no expiry!\n")
    else:
        desc_lines.append("5\ufe0f\u20e3 *Virtual Account*")
        desc_lines.append("   Get your own permanent account number. Save it and use it for all future payments — no expiry!\n")

    desc_lines.append("\U0001f512 All payments are secured by Flutterwave")

    send_text(to, "\n".join(desc_lines))

    # ── Then send interactive buttons ──────────────────────
    if saved_card:
        send_buttons(
            to,
            header="\U0001f4b3 Choose Payment Method",
            body=f"Tap your preferred option below:",
            buttons=[
                {"id": "pay_saved_card", "title": f"\U0001f4b3 Card ...{saved_card['last4']}"},
                {"id": "pay_new_card",   "title": "\U0001f195 New Card"},
                {"id": "pay_bank_transfer", "title": "\U0001f3e6 Bank Transfer"},
            ],
            footer="More options below \u2193"
        )
        send_buttons(
            to,
            body="More payment options:",
            buttons=[
                {"id": "pay_ussd", "title": "\U0001f4f1 USSD (No Internet)"},
                {"id": "pay_virtual_account", "title": "\U0001f3e6 Virtual Account"},
            ]
        )
    else:
        send_buttons(
            to,
            header="\U0001f4b3 Choose Payment Method",
            body="Tap your preferred option below:",
            buttons=[
                {"id": "pay_new_card",      "title": "\U0001f4b3 Pay with Card"},
                {"id": "pay_bank_transfer", "title": "\U0001f3e6 Bank Transfer"},
                {"id": "pay_ussd",          "title": "\U0001f4f1 USSD (No Internet)"},
            ],
            footer="More options below \u2193"
        )
        send_buttons(
            to,
            body="More payment options:",
            buttons=[
                {"id": "pay_virtual_account", "title": "\U0001f3e6 Virtual Account"},
            ]
        )


def handle_saved_card_payment(to: str, state: dict):
    """Charge previously saved card token directly"""
    saved_card = get_card_token(to)
    if not saved_card:
        send_text(to, "No saved card found. Please use a new card.")
        handle_new_card_payment(to, state)
        return

    amount = state.get("amount", "0")
    tx_ref = f"VAS-{uuid.uuid4().hex[:8].upper()}"
    state["tx_ref"] = tx_ref

    send_text(to, f"\u23f3 Charging card ending in *{saved_card['last4']}*...\nAmount: \u20a6{amount}")

    try:
        url = f"{FLW_BASE_URL}/tokenized-charges"
        headers = {
            "Authorization": f"Bearer {FLW_SECRET_KEY}",
            "Content-Type": "application/json"
        }
        payload = {
            "token": saved_card["token"],
            "currency": "NGN",
            "country": "NG",
            "amount": amount,
            "email": saved_card["email"],
            "tx_ref": tx_ref,
            "narration": "VAS Bill Payment"
        }
        r = requests.post(url, headers=headers, json=payload, timeout=15)
        data = r.json()

        if data.get("data", {}).get("status") == "successful":
            # Complete VAS payment
            ok, result = pay(state)
            state.clear()
            if ok:
                resp = (result or {}).get("Response", {})
                ref = resp.get("transactionRef") or resp.get("ref") or tx_ref
                send_text(to, f"\U0001f389 *Payment Successful!*\n\U0001f4b3 Card: ...{saved_card['last4']}\n\U0001f9fe Reference: {ref}")
            else:
                send_text(to, "\u274c Card charged but bill payment failed. Contact support.")
            send_main_menu(to)
        else:
            send_text(to, f"\u274c Card charge failed: {data.get('message', 'Unknown error')}\n\nPlease try another payment method.")
            do_payment(to, True, state)
    except Exception as e:
        print(f"\u274c Tokenized charge error: {e}")
        send_text(to, "\u274c Payment failed. Please try another method.")
        do_payment(to, True, state)


def handle_new_card_payment(to: str, state: dict):
    """Generate Flutterwave payment link for card payment with tokenization"""
    amount = state.get("amount", "0")
    tx_ref = f"VAS-{uuid.uuid4().hex[:8].upper()}"
    state["tx_ref"] = tx_ref
    state["last_action"] = "awaiting_card_payment"

    try:
        url = f"{FLW_BASE_URL}/payments"
        headers = {
            "Authorization": f"Bearer {FLW_SECRET_KEY}",
            "Content-Type": "application/json"
        }
        payload = {
            "tx_ref": tx_ref,
            "amount": amount,
            "currency": "NGN",
            "redirect_url": "https://your-domain.com/payment-callback",
            "payment_options": "card",
            "customer": {
                "email": f"{to}@vas.com",
                "phone_number": to,
                "name": f"Customer {to[-4:]}"
            },
            "customizations": {
                "title": "VAS Bill Payment",
                "description": "Secure bill payment"
            },
            "meta": {
                "sender_phone": to
            }
        }
        r = requests.post(url, headers=headers, json=payload, timeout=15)
        data = r.json()
        link = data.get("data", {}).get("link")

        if link:
            send_text(
                to,
                f"\U0001f4b3 *Pay with Card*\n\n"
                f"Amount: \u20a6{amount}\n"
                f"Reference: {tx_ref}\n\n"
                f"\U0001f447 Tap to pay securely:\n{link}\n\n"
                f"_\U0001f512 Your card will be saved for faster future payments_\n"
                f"_Link expires in 1 hour_"
            )
        else:
            send_text(to, "\u274c Could not generate payment link. Please try another method.")
    except Exception as e:
        print(f"\u274c Card payment link error: {e}")
        send_text(to, "\u274c Payment link failed. Please try another method.")


def handle_bank_transfer(to: str, state: dict):
    """Generate dynamic virtual account for one-time bank transfer"""
    amount = state.get("amount", "0")
    tx_ref = f"VAS-{uuid.uuid4().hex[:8].upper()}"
    state["tx_ref"] = tx_ref
    state["last_action"] = "awaiting_bank_transfer"

    send_text(to, "\u23f3 Generating your payment account...")

    try:
        # First create/get customer
        cust_url = f"{FLW_BASE_URL}/customers"
        headers = {
            "Authorization": f"Bearer {FLW_SECRET_KEY}",
            "Content-Type": "application/json"
        }
        cust_payload = {
            "email": f"{to}@vas.com",
            "phone": to,
            "name": f"Customer {to[-4:]}"
        }
        cust_r = requests.post(cust_url, headers=headers, json=cust_payload, timeout=15)
        cust_data = cust_r.json()
        customer_id = cust_data.get("data", {}).get("id")

        if not customer_id:
            raise Exception("Could not create customer")

        # Create dynamic virtual account
        va_url = f"{FLW_BASE_URL.replace('/v3', '')}/virtual-accounts"
        va_payload = {
            "reference": tx_ref,
            "customer_id": str(customer_id),
            "amount": float(amount),
            "currency": "NGN",
            "account_type": "dynamic",
            "expiry": 3600,  # 1 hour
            "narration": "VAS Bill Payment"
        }
        va_r = requests.post(va_url, headers=headers, json=va_payload, timeout=15)
        va_data = va_r.json()
        account = va_data.get("data", {})

        acc_number = account.get("account_number")
        bank_name = account.get("bank_name", "Wema Bank")
        acc_name = account.get("account_name", "VAS Collections")

        if acc_number:
            send_text(
                to,
                f"\U0001f3e6 *Bank Transfer Details*\n\n"
                f"Bank: *{bank_name}*\n"
                f"Account: *{acc_number}*\n"
                f"Name: *{acc_name}*\n"
                f"Amount: *\u20a6{amount}*\n"
                f"Reference: {tx_ref}\n\n"
                f"\u23f0 *Expires in 1 hour*\n"
                f"_Transfer exactly \u20a6{amount} to complete payment_"
            )
        else:
            send_text(to, "\u274c Could not generate account. Please try another method.")

    except Exception as e:
        print(f"\u274c Bank transfer error: {e}")
        send_text(to, "\u274c Bank transfer setup failed. Please try another method.")


def handle_virtual_account(to: str, state: dict):
    """Create or retrieve permanent virtual account for user"""
    # Check if user already has a virtual account
    existing_va = get_virtual_account(to)
    amount = state.get("amount", "0")

    if existing_va:
        send_text(
            to,
            f"\U0001f3e6 *Your Dedicated Payment Account*\n\n"
            f"Bank: *{existing_va['bank_name']}*\n"
            f"Account: *{existing_va['account_number']}*\n"
            f"Name: *{existing_va['account_name']}*\n\n"
            f"Amount to transfer: *\u20a6{amount}*\n\n"
            f"_This is your permanent account — use it anytime!_"
        )
        state["last_action"] = "awaiting_bank_transfer"
        state["tx_ref"] = existing_va["reference"]
        return

    send_text(to, "\u23f3 Setting up your permanent payment account...")

    try:
        cust_url = f"{FLW_BASE_URL}/customers"
        headers = {
            "Authorization": f"Bearer {FLW_SECRET_KEY}",
            "Content-Type": "application/json"
        }
        cust_payload = {
            "email": f"{to}@vas.com",
            "phone": to,
            "name": f"Customer {to[-4:]}"
        }
        cust_r = requests.post(cust_url, headers=headers, json=cust_payload, timeout=15)
        customer_id = cust_r.json().get("data", {}).get("id")

        if not customer_id:
            raise Exception("Customer creation failed")

        tx_ref = f"VAS-STATIC-{to}"
        va_url = f"{FLW_BASE_URL.replace('/v3', '')}/virtual-accounts"
        va_payload = {
            "reference": tx_ref,
            "customer_id": str(customer_id),
            "amount": 0,            # 0 = accept any amount
            "currency": "NGN",
            "account_type": "static",  # permanent
            "narration": "VAS Bill Payment"
        }
        va_r = requests.post(va_url, headers=headers, json=va_payload, timeout=15)
        va_data = va_r.json().get("data", {})

        acc_number = va_data.get("account_number")
        bank_name = va_data.get("bank_name", "Wema Bank")
        acc_name = va_data.get("account_name", "VAS Collections")

        if acc_number:
            save_virtual_account(to, acc_number, bank_name, acc_name, tx_ref)
            state["last_action"] = "awaiting_bank_transfer"
            state["tx_ref"] = tx_ref

            send_text(
                to,
                f"\u2705 *Permanent Account Created!*\n\n"
                f"Bank: *{bank_name}*\n"
                f"Account: *{acc_number}*\n"
                f"Name: *{acc_name}*\n\n"
                f"Amount to transfer: *\u20a6{amount}*\n\n"
                f"_Save this account — use it for all future payments!_"
            )
        else:
            send_text(to, "\u274c Could not create virtual account. Please try bank transfer instead.")

    except Exception as e:
        print(f"\u274c Virtual account error: {e}")
        send_text(to, "\u274c Virtual account setup failed. Please try another method.")


def handle_ussd_payment(to: str, state: dict):
    """Initiate USSD payment"""
    amount = state.get("amount", "0")
    state["last_action"] = "awaiting_ussd_bank"

    # Store Nigerian banks that support USSD
    ussd_banks = [
        {"name": "GTBank", "code": "*737#"},
        {"name": "Access Bank", "code": "*901#"},
        {"name": "Zenith Bank", "code": "*966#"},
        {"name": "First Bank", "code": "*894#"},
        {"name": "UBA", "code": "*919#"},
        {"name": "Sterling Bank", "code": "*822#"},
    ]

    state["ussd_banks"] = ussd_banks

    rows = [{"id": f"ussd_{i}", "title": f"{b['name']} ({b['code']})"}
            for i, b in enumerate(ussd_banks)]

    send_list(
        to,
        header="\U0001f4f1 USSD Payment",
        body=f"Amount: \u20a6{amount}\n\nSelect your bank to get USSD payment code:",
        btn_label="Select Bank",
        sections=[{"title": "Supported Banks", "rows": rows}],
        footer="Works without internet connection"
    )


def complete_ussd_payment(to: str, bank_idx: int, state: dict):
    """Generate USSD code for selected bank via Flutterwave"""
    ussd_banks = state.get("ussd_banks", [])
    if bank_idx < 0 or bank_idx >= len(ussd_banks):
        send_text(to, "Invalid bank selection. Please try again.")
        handle_ussd_payment(to, state)
        return

    bank = ussd_banks[bank_idx]
    amount = state.get("amount", "0")
    tx_ref = f"VAS-{uuid.uuid4().hex[:8].upper()}"
    state["tx_ref"] = tx_ref
    state["last_action"] = "awaiting_ussd_payment"

    send_text(to, f"\u23f3 Generating USSD code for {bank['name']}...")

    try:
        # Get bank code from Flutterwave
        banks_url = f"{FLW_BASE_URL}/banks?country=NG"
        headers = {"Authorization": f"Bearer {FLW_SECRET_KEY}"}
        banks_r = requests.get(banks_url, headers=headers, timeout=15)
        all_banks = banks_r.json().get("data", [])

        # Find matching bank code
        bank_code = next(
            (b["code"] for b in all_banks if bank["name"].lower() in b["name"].lower()),
            None
        )

        if not bank_code:
            # Fallback: show manual USSD instructions
            send_text(
                to,
                f"\U0001f4f1 *USSD Payment - {bank['name']}*\n\n"
                f"1. Dial {bank['code']} on your phone\n"
                f"2. Select \"Pay Bills\" or \"Transfer\"\n"
                f"3. Enter amount: \u20a6{amount}\n"
                f"4. Use reference: {tx_ref}\n\n"
                f"_After payment, reply *done* to confirm_"
            )
            return

        # Create USSD charge via Flutterwave
        pm_url = f"{FLW_BASE_URL}/payment-methods"
        pm_payload = {
            "type": "ussd",
            "ussd": {"account_bank": bank_code},
            "amount": float(amount),
            "currency": "NGN",
            "tx_ref": tx_ref,
            "email": f"{to}@vas.com",
            "phone_number": to,
            "narration": "VAS Bill Payment"
        }
        pm_r = requests.post(pm_url, headers={**headers, "Content-Type": "application/json"},
                             json=pm_payload, timeout=15)
        pm_data = pm_r.json()

        ussd_code = pm_data.get("data", {}).get("payment_code") or                     pm_data.get("meta", {}).get("authorization", {}).get("note")

        if ussd_code:
            send_text(
                to,
                f"\U0001f4f1 *USSD Payment Code*\n\n"
                f"Bank: *{bank['name']}*\n"
                f"Amount: *\u20a6{amount}*\n\n"
                f"Dial this code:\n*{ussd_code}*\n\n"
                f"Reference: {tx_ref}\n"
                f"_Code expires in 20 minutes_"
            )
        else:
            # Fallback to manual USSD
            send_text(
                to,
                f"\U0001f4f1 *Pay via {bank['name']} USSD*\n\n"
                f"1. Dial {bank['code']}\n"
                f"2. Follow prompts to transfer\n"
                f"3. Amount: \u20a6{amount}\n"
                f"4. Reference: {tx_ref}\n\n"
                f"_Reply *done* after payment_"
            )
    except Exception as e:
        print(f"\u274c USSD error: {e}")
        send_text(
            to,
            f"\U0001f4f1 *Pay via {bank['name']} USSD*\n\n"
            f"Dial: *{bank['code']}*\n"
            f"Amount: \u20a6{amount}\n"
            f"Reference: {tx_ref}\n\n"
            f"_Reply *done* after payment to confirm_"
        )
def do_try_again(to: str, state: dict):
    last = state.get("last_action")

    if last == "categories":
        cats = get_categories()
        if not cats:
            send_text(to, "Still unable to load. Please try later.")
            return
        state["categories"] = cats
        state["cat_page"] = 0
        send_categories(to, cats, page=0)

    elif last == "billers":
        cat_id = state.get("last_category")
        if not cat_id:
            send_main_menu(to)
            return
        billers = get_billers(cat_id)
        if not billers:
            send_text(to, "Still unable to load billers. Please try later.")
            return
        state["billers"] = billers
        send_billers(to, billers, state.get("selected_cat_name", ""))

    elif last == "biller_fields":
        biller_id = state.get("last_biller_id")
        if not biller_id:
            send_main_menu(to)
            return
        fields, products = get_biller_fields(biller_id)
        if not fields:
            send_text(to, "Still unable to load. Please try later.")
            return
        req_fields = required_fields(fields)
        state.update({
            "biller_fields": fields, "product_list": products,
            "required_fields": req_fields, "field_index": 0, "field_inputs": {}
        })
        first = req_fields[0]
        send_text(to, f"✅ Ready!\nEnter your *{first.get('FieldName', first.get('FieldId'))}*:")

    elif last == "validate":
        ok, data = validate(state)
        if not ok:
            send_text(to, "Still unable to validate. Please try later.")
            return
        state["validation_response"] = data
        send_confirm(to, "✅ Validation successful. Confirm payment?")

    else:
        send_main_menu(to)


# -------------------------
# WEBHOOK ENDPOINTS
# -------------------------
@app.route("/whatsapp", methods=["GET"])
def verify():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")
    if mode == "subscribe" and token == META_VERIFY_TOKEN:
        print("✅ Webhook verified!")
        return challenge, 200
    return "Forbidden", 403


@app.route("/whatsapp", methods=["POST"])
def receive():
    data = request.get_json()
    try:
        value = data["entry"][0]["changes"][0]["value"]

        if "statuses" in value and "messages" not in value:
            return jsonify({"status": "ok"}), 200
        if "messages" not in value:
            return jsonify({"status": "ok"}), 200

        msg = value["messages"][0]
        sender = msg["from"]
        mark_read(msg.get("id"))

        # Extract text or button ID
        button_id = None
        msg_type = msg.get("type")

        if msg_type == "text":
            text = msg["text"]["body"].strip()
        elif msg_type == "interactive":
            it = msg.get("interactive", {})
            if it.get("type") == "button_reply":
                button_id = it["button_reply"]["id"]
                text = it["button_reply"]["title"].strip()
            elif it.get("type") == "list_reply":
                button_id = it["list_reply"]["id"]
                text = it["list_reply"]["title"].strip()
            else:
                text = ""
        else:
            send_text(sender, "Sorry, I only support text messages.")
            return jsonify({"status": "ok"}), 200

        print(f"📱 {sender}: '{text}' btn={button_id}")

        state = SESSION_STATE.setdefault(sender, {})
        last = state.get("last_action")
        tl = text.lower().strip()

        # ── BUTTONS ──────────────────────────────────────
        if button_id == "pay_bills":
            do_pay_bills(sender, state)

        elif button_id == "check_status":
            send_text(sender, "📋 *Transaction History* coming soon!\n\nReply *menu* to go back.")

        elif button_id == "contact_support":
            send_buttons(
                sender,
                header="🆘 Help & Support",
                body="How can we help you?",
                buttons=[
                    {"id": "pay_bills",  "title": "💡 Pay Bills"},
                    {"id": "main_menu",  "title": "🏠 Main Menu"},
                ]
            )

        elif button_id == "main_menu":
            state.clear()
            send_main_menu(sender)

        elif button_id and button_id.startswith("cat_page_"):
            # Navigate to next/previous page of categories
            page = int(button_id.replace("cat_page_", ""))
            state["cat_page"] = page
            cats = state.get("categories", [])
            send_categories(sender, cats, page=page)

        elif button_id and button_id.startswith("cat_"):
            do_select_category(sender, button_id.replace("cat_", ""), state)

        elif button_id and button_id.startswith("biller_"):
            do_select_biller(sender, button_id.replace("biller_", ""), state)

        elif button_id == "confirm_yes":
            do_payment(sender, True, state)

        elif button_id == "confirm_no":
            do_payment(sender, False, state)

        elif button_id == "pay_saved_card":
            handle_saved_card_payment(sender, state)

        elif button_id == "pay_new_card":
            handle_new_card_payment(sender, state)

        elif button_id == "pay_bank_transfer":
            handle_bank_transfer(sender, state)

        elif button_id == "pay_virtual_account":
            handle_virtual_account(sender, state)

        elif button_id == "pay_ussd":
            handle_ussd_payment(sender, state)

        elif button_id and button_id.startswith("ussd_"):
            bank_idx = int(button_id.replace("ussd_", ""))
            complete_ussd_payment(sender, bank_idx, state)

        # ── KEYWORDS ─────────────────────────────────────
        elif tl in ("done", "paid", "transferred", "complete"):
            # User confirms manual payment done
            last = state.get("last_action")
            if last in ("awaiting_ussd_payment", "awaiting_bank_transfer"):
                send_text(sender, "\u23f3 Verifying your payment...\nWe will notify you once confirmed.")
                state["last_action"] = "payment_pending"
            else:
                send_main_menu(sender)

        elif tl in TRY_AGAIN_KEYWORDS:
            do_try_again(sender, state)

        elif tl in BACK_KEYWORDS or any(k in tl for k in BACK_KEYWORDS):
            state.clear()
            send_main_menu(sender)

        # ── STATE MACHINE ─────────────────────────────────
        elif last == "awaiting_amount":
            # User typed the amount
            try:
                amount = float(text.strip().replace(",", "").replace("\u20a6", ""))
                state["amount"] = str(amount)
                state["last_action"] = "awaiting_payment_method"
                do_payment(sender, True, state)
            except ValueError:
                send_text(sender, "Please enter a valid amount (numbers only).\nExample: 5000")

        elif last == "categories":
            do_select_category(sender, text.strip(), state)

        elif last == "billers":
            do_select_biller(sender, text.strip(), state)

        elif last == "biller_fields":
            do_field_input(sender, text, state)

        elif last == "validate":
            if tl in ("yes", "y", "confirm", "ok", "okay"):
                do_payment(sender, True, state)
            elif tl in ("no", "cancel", "nope"):
                do_payment(sender, False, state)
            else:
                send_confirm(sender, "Please tap ✅ YES to pay or ❌ NO to cancel.")

        # ── INTENT DETECTION ─────────────────────────────
        else:
            intent = detect_intent(text)

            if intent == "greeting":
                send_main_menu(sender)
            elif intent == "pay_bills":
                do_pay_bills(sender, state)
            elif intent == "try_again":
                do_try_again(sender, state)
            elif intent == "go_back":
                state.clear()
                send_main_menu(sender)
            else:
                send_buttons(
                    sender,
                    body="I'm not sure what you mean. 🤔\nWhat would you like to do?",
                    buttons=[
                        {"id": "pay_bills",       "title": "💡 Pay Bills"},
                        {"id": "main_menu",        "title": "🏠 Main Menu"},
                        {"id": "contact_support",  "title": "🆘 Help"},
                    ]
                )

    except (KeyError, IndexError) as e:
        print(f"⚠️ Parse error: {e}")

    return jsonify({"status": "ok"}), 200


@app.route("/flutterwave-webhook", methods=["POST"])
def flutterwave_webhook():
    """Receive payment confirmations from Flutterwave"""
    # Verify webhook signature
    signature = request.headers.get("verif-hash")
    if FLW_WEBHOOK_SECRET and signature != FLW_WEBHOOK_SECRET:
        print("\u274c Invalid Flutterwave webhook signature")
        return "Unauthorized", 401

    data = request.get_json()
    event = data.get("event")
    tx_data = data.get("data", {})

    print(f"\U0001f4e8 Flutterwave webhook: {event}")

    if event == "charge.completed":
        status = tx_data.get("status")
        tx_ref = tx_data.get("tx_ref", "")
        amount = tx_data.get("amount")
        phone = tx_data.get("customer", {}).get("phone_number", "")
        email = tx_data.get("customer", {}).get("email", "")

        # Save card token if available
        card = tx_data.get("card", {})
        token = card.get("token")
        last4 = card.get("last_4digits")
        if token and last4 and phone:
            save_card_token(phone, token, last4, email)
            print(f"\U0001f512 Card token saved for {phone}: ...{last4}")

        if status == "successful":
            # Find matching session by tx_ref
            sender = None
            matched_state = None
            for s, st in SESSION_STATE.items():
                if st.get("tx_ref") == tx_ref:
                    sender = s
                    matched_state = st
                    break

            if sender and matched_state:
                # Complete VAS bill payment
                send_text(sender, "\u23f3 Payment received! Processing your bill...")
                ok, result = pay(matched_state)
                matched_state.clear()

                if ok:
                    resp = (result or {}).get("Response", {})
                    ref = resp.get("transactionRef") or resp.get("ref") or tx_ref
                    send_text(sender,
                        f"\U0001f389 *Payment Successful!*\n\n"
                        f"\U0001f4b0 Amount: \u20a6{amount}\n"
                        f"\U0001f9fe Reference: {ref}\n\n"
                        f"Your bill has been paid! \u26a1"
                    )
                    if token:
                        send_text(sender, f"\U0001f512 Card ending *{last4}* saved for faster payments next time!")
                else:
                    send_text(sender, "\u274c Payment received but bill payment failed. Contact support.")
                send_main_menu(sender)
            else:
                print(f"\u26a0\ufe0f No session found for tx_ref: {tx_ref}")

    elif event == "transfer.completed":
        # Bank transfer / virtual account payment received
        tx_ref = tx_data.get("reference", "")
        amount = tx_data.get("amount")
        sender_phone = None

        for s, st in SESSION_STATE.items():
            if st.get("tx_ref") == tx_ref:
                sender_phone = s
                matched_state = st
                break

        if sender_phone:
            send_text(sender_phone, f"\u2705 Transfer of \u20a6{amount} received!\n\u23f3 Processing your bill...")
            ok, result = pay(matched_state)
            matched_state.clear()

            if ok:
                resp = (result or {}).get("Response", {})
                ref = resp.get("transactionRef") or tx_ref
                send_text(sender_phone, f"\U0001f389 *Bill Payment Successful!*\n\U0001f9fe Ref: {ref}")
            else:
                send_text(sender_phone, "\u274c Transfer received but bill failed. Contact support.")
            send_main_menu(sender_phone)

    return jsonify({"status": "ok"}), 200


@app.route("/", methods=["GET"])
def health():
    return jsonify({"status": "running", "bot": "VAS Bill Payment Bot"})


if __name__ == "__main__":
    print("🚀 VAS Bill Payment Bot — No Dialogflow!")
    app.run(debug=True, port=5001, host="0.0.0.0")