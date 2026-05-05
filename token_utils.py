import os
from datetime import datetime
import time
import requests
from dotenv import load_dotenv
from flask import Flask, request, jsonify
from twilio.twiml.messaging_response import MessagingResponse
from google.cloud import dialogflow_v2 as dialogflow

from create_hash import create_hash
import jwt

# Simple in-memory token cache
_vas_token_cache = {
    "access": None,
    "refresh": None,
    "expires_at": 0,  # unix timestamp
}


def _fetch_new_vas_tokens():
    from dotenv import load_dotenv

    load_dotenv()
    """
    Call /api/token to get new access/refresh tokens and update cache.
    """
    url = os.getenv("VAS_TOKEN_URL", "http://127.0.0.1:8001/api/token")
    email = os.getenv("VAS_LOGIN_EMAIL")
    password = os.getenv("VAS_LOGIN_PASSWORD")

    payload = {
        "email": "admin@gmail.com",
        "password": "admin",
    }

    r = requests.post(url, json=payload, timeout=10)

    print("fola", r.text)
    r.raise_for_status()
    data = r.json()
    print("🔐 Login response:", data)

    access = data.get("access")
    refresh = data.get("refresh")

    if not access:
        raise RuntimeError("No access token returned from VAS /api/token")

    # Decode JWT to get expiry (no signature verification needed here)
    decoded = jwt.decode(access, options={"verify_signature": False, "verify_exp": False})
    exp = decoded.get("exp")
    if not exp:
        # fallback: 50 minutes from now if no exp
        exp = int(time.time()) + (50 * 60)

    # small safety margin (60 seconds before real expiry)
    _vas_token_cache["access"] = access
    _vas_token_cache["refresh"] = refresh
    _vas_token_cache["expires_at"] = exp - 60

    return access


def get_vas_access_token():
    """
    Return a valid access token from cache if not expired,
    otherwise fetch a new one from /api/token.
    """
    now = int(time.time())
    if _vas_token_cache["access"] and now < _vas_token_cache["expires_at"]:
        # still valid
        return _vas_token_cache["access"]

    # expired or missing → fetch new
    return _fetch_new_vas_tokens()
