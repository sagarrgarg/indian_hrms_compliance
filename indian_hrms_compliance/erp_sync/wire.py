"""How two sites know each other: keys, signed requests, signed replies (protocol HS1).

The same file is in the HRMS (indian_hrms_compliance/erp_sync/wire.py) and in the app HRMS Client on each
ERP (hrms_client/wire.py). It imports nothing of either, and a test compares the two copies.

Every site has an Ed25519 key pair and shares only the public half. A request signature covers the path, the
HRMS it is meant for, the site that sends it, the time, a number used once and the body, so a copied request
cannot be changed, sent elsewhere or sent again. A reply is signed too and names the request it answers.
"""

import base64
import binascii
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PROTOCOL = "HS1"
SITE, KEY, TIME, NONCE, SIGNATURE = "X-HS-Site", "X-HS-Key", "X-HS-Time", "X-HS-Nonce", "X-HS-Signature"
# seconds a clock may be off; a nonce is remembered for twice as long
WINDOW = 300
NONCE_RE = re.compile(r"^[0-9a-f]{32}$")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_RE = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*$")


class WireError(ValueError):
	pass


# keys -----------------------------------------------------------------------


def new_key_pair() -> tuple[str, str]:
	"""(private, public), each the base64 of 32 bytes."""
	private = Ed25519PrivateKey.generate()
	raw = serialization.Encoding.Raw
	return (
		_encode(private.private_bytes(raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())),
		_encode(private.public_key().public_bytes(raw, serialization.PublicFormat.Raw)),
	)


def is_public_key(value) -> bool:
	try:
		Ed25519PublicKey.from_public_bytes(_decode(value, 32))
		return True
	except ValueError:
		return False


def key_id(public_key: str) -> str:
	return hashlib.sha256(_decode(public_key, 32)).hexdigest()


def code_of(public_key: str) -> str:
	"""The site code people compare: the first 128 bits of the key id, in groups of four."""
	digest = key_id(public_key)[:32].upper()
	return " ".join(digest[i : i + 4] for i in range(0, 32, 4))


def same_code(typed, public_key: str) -> bool:
	return re.sub(r"[^0-9A-Z]", "", str(typed or "").upper()) == code_of(public_key).replace(" ", "")


def _sign(private_key: str, message: bytes) -> str:
	return _encode(Ed25519PrivateKey.from_private_bytes(_decode(private_key, 32)).sign(message))


def _verified(public_key, message: bytes, signature) -> bool:
	try:
		Ed25519PublicKey.from_public_bytes(_decode(public_key, 32)).verify(_decode(signature, 64), message)
		return True
	except (InvalidSignature, ValueError):
		return False


def _encode(raw: bytes) -> str:
	return base64.b64encode(raw).decode()


def _decode(value, length: int) -> bytes:
	if not isinstance(value, str):
		raise WireError("expected base64 text")
	try:
		raw = base64.b64decode(value.encode(), validate=True)
	except (binascii.Error, ValueError):
		raise WireError("not valid base64")
	if len(raw) != length:
		raise WireError("wrong length")
	return raw


# requests and replies -------------------------------------------------------


def packed(data) -> bytes:
	return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()


def in_time(timestamp: int) -> bool:
	return abs(time.time() - timestamp) <= WINDOW


def _request_text(path, hrms_url, site_url, timestamp, nonce, body: bytes) -> bytes:
	digest = hashlib.sha256(body).hexdigest()
	return "\n".join((PROTOCOL, "POST", path, hrms_url, site_url, str(timestamp), nonce, digest)).encode()


def sign_request(private_key, public_key, path, hrms_url, site_url, body: bytes) -> dict:
	"""The headers of a signed request."""
	timestamp, nonce = int(time.time()), secrets.token_hex(16)
	return {
		SITE: site_url,
		KEY: key_id(public_key),
		TIME: str(timestamp),
		NONCE: nonce,
		SIGNATURE: _sign(private_key, _request_text(path, hrms_url, site_url, timestamp, nonce, body)),
	}


def request_is_signed(public_key, path, hrms_url, site_url, timestamp, nonce, body: bytes, signature) -> bool:
	return _verified(public_key, _request_text(path, hrms_url, site_url, timestamp, nonce, body), signature)


def _reply_text(nonce, timestamp, payload: str) -> bytes:
	digest = hashlib.sha256(payload.encode()).hexdigest()
	return "\n".join((f"{PROTOCOL}-REPLY", nonce, str(timestamp), digest)).encode()


def sign_reply(private_key, nonce, data: dict) -> dict:
	payload, timestamp = packed(data).decode(), int(time.time())
	return {
		"protocol": PROTOCOL,
		"payload": payload,
		"time": timestamp,
		"signature": _sign(private_key, _reply_text(nonce, timestamp, payload)),
	}


def open_reply(public_key, nonce, reply) -> dict:
	"""What the HRMS answered, once it is certain that the HRMS answered it, and to this request."""
	if not isinstance(reply, dict) or reply.get("protocol") != PROTOCOL:
		raise WireError("the reply is not signed")
	payload, timestamp, signature = reply.get("payload"), reply.get("time"), reply.get("signature")
	if not isinstance(payload, str) or not isinstance(timestamp, int) or not isinstance(signature, str):
		raise WireError("the signed reply is incomplete")
	if not in_time(timestamp):
		raise WireError("the clocks of the two sites are more than five minutes apart")
	if not _verified(public_key, _reply_text(nonce, timestamp, payload), signature):
		raise WireError("the signature is not that of the HRMS this site is connected to")
	return json.loads(payload)


# addresses ------------------------------------------------------------------


def clean_url(value, allow_http=False) -> str:
	"""scheme://host[:port] in lower case. Addresses are compared as text, so there is one way to write one."""
	raw = (value or "").strip()
	parts = urlsplit(raw)
	scheme = parts.scheme.lower()
	if scheme != "https" and not (scheme == "http" and allow_http):
		raise WireError("The address must start with https://")
	if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
		raise WireError("Enter only the address of the site, like https://erp.example.com")
	host = (parts.hostname or "").lower()
	if len(host) > 253 or not _HOST_RE.match(host):
		raise WireError("The address has no valid host name")
	try:
		port = parts.port
	except ValueError:
		raise WireError("The port in the address is not valid")
	default = 443 if scheme == "https" else 80
	return f"{scheme}://{host}" if port in (None, default) else f"{scheme}://{host}:{port}"
