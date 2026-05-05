import os
import hashlib
import hmac
import json
import os

from dotenv import load_dotenv

load_dotenv()


def create_hash(payload) -> bool:
    hash_signature_key = os.getenv('HASH_SIGNATURE_KEY', 'HASH_SIGNATURE_KEY')
    hashed_key_bytes = hash_signature_key.encode('utf-8')
    payload_string = json.dumps(payload, separators=(",", ":"))
    payload_bytes = payload_string.encode('utf-8')
    expected_signature = hmac.new(hashed_key_bytes, payload_bytes, hashlib.sha256).hexdigest()

    return expected_signature
