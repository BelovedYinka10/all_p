# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Running the App

```bash
python app.py
```

Runs Flask on `0.0.0.0:5001` with debug mode. Requires `.env` file with environment variables configured.

## Required Environment Variables

- `DIALOGFLOW_PROJECT_ID` - Google Dialogflow project ID
- `GOOGLE_APPLICATION_CREDENTIALS` - Path to Dialogflow service account JSON (defaults to `dialogflow-key.json`)
- `VAS_PRESENTMENT_URL` - VAS API endpoint for bill payment operations
- `VAS_TOKEN_URL` - VAS API token endpoint
- `VAS_LOGIN_EMAIL` / `VAS_LOGIN_PASSWORD` - VAS API credentials
- `HASH_SIGNATURE_KEY` - HMAC-SHA256 signing key for API requests

## Architecture

This is a WhatsApp bill payment chatbot with two entry points that share the same state machine:

1. **`/whatsapp`** - Twilio webhook. Uses a local state machine for sequential steps (category → biller → fields → validate → pay). Falls back to Dialogflow only for initial intent detection.

2. **`/dialogflow`** - Dialogflow fulfillment webhook. Handles all intents (PayBills, SelectBillCategory, SelectBiller, ProvideFieldValue, TryAgain) with the same VAS API calls.

### Flow

```
User message → /whatsapp → state-based routing OR Dialogflow
                                    ↓
                          VAS API (via post_presentment)
                                    ↓
                          Response back via Twilio TwiML
```

### State Machine (`SESSION_STATE`)

In-memory dict keyed by session ID. The `last_action` field drives routing:
- `categories` → expecting category number
- `billers` → expecting biller number
- `biller_fields` → expecting field input values
- `validate` → expecting YES/NO payment confirmation

### VAS API IDs

All VAS calls go through `post_presentment()` with an `id` field:
- `001` - Get bill categories
- `002` - Get billers for a category
- `003` - Get biller fields/products
- `004` - Validate customer
- `005` - Submit payment

### Key Modules

- `token_utils.py` - JWT token cache with auto-refresh (decodes token to check expiry)
- `create_hash.py` - HMAC-SHA256 signature generation for `X-Hash-Signature` header

## Known Issues

- `msisdn` is hardcoded as `"2348033502171"` for dev/test
- `token_utils.py` has hardcoded credentials (`"admin@gmail.com"/"admin"`) instead of using env vars
- `create_hash.py` uses `hmac.new` (should be `hmac.HMAC` or the function is named incorrectly — `hmac.new` doesn't exist in Python's hmac module)
- Session state is in-memory only (lost on restart)