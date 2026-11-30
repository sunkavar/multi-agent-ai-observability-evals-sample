"""Thin client for restaurant-svc's menu, and the dish photos' URLs (CloudFront signed URLs in AWS)."""

import base64
import datetime
import logging
import os
import threading
import time
from functools import lru_cache
from urllib.parse import quote, urlsplit

import boto3
import httpx
from botocore.config import Config
from botocore.signers import CloudFrontSigner
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from context import service_headers

SERVICES_URL = os.environ.get("SERVICES_URL", "http://localhost:18086").rstrip("/")
ENV_NAME = os.environ.get("VEGASEATS_ENV", "dev")
_client = httpx.Client(timeout=10.0)
log = logging.getLogger(__name__)
# Signed URLs last a few days and expire at a UTC midnight, so a photo keeps one URL all day and stays cached.
SIGNED_URL_DAYS = 7
# Thumbnails for inline display in traces, at <base>thumbs/<image>.
THUMBS = "thumbs/"
THUMB_MAX_BYTES = 32 * 1024  # a 240 px thumbnail is 4-9 KB; anything bigger isn't one
# One download, a retry included. It runs in the background from the moment a dish is picked, so the reply doesn't wait
# for it beyond the Menu agent's THUMBS_WAIT_S.
THUMB_TIMEOUT_S = 6.0
THUMB_ATTEMPT_S = 3.0  # one attempt, so a stalled first one still leaves time for the retry
# Re-read the signing key this often, so a rotated key is picked up within minutes.
SIGNER_TTL_S = 300
# After a failed read, wait this long before retrying, so the turn isn't held up; the old key keeps signing.
SIGNER_RETRY_S = 60
_signer = {"next_read": float("-inf"), "signer": None}
_signer_lock = threading.Lock()
# Its own session: boto3's default isn't thread-safe. VEGASEATS_PHOTOS_PROFILE is for local runs only.
_session = boto3.session.Session(profile_name=os.environ.get("VEGASEATS_PHOTOS_PROFILE") or None)


def menu(place_id):
    """GET /restaurants/{place_id}/menu: {place_id, name, dishes}, or {"error": ...} for an unknown restaurant."""
    # Escaped: a place_id comes from the caller's payload and must stay one path segment.
    url = f"{SERVICES_URL}/restaurants/{quote(str(place_id), safe='')}/menu"
    response = _client.get(url, headers=service_headers())
    if response.status_code == 404:
        return {"place_id": place_id, "error": f"no restaurant {place_id}", "dishes": []}
    response.raise_for_status()
    return response.json()


@lru_cache
def images_base_url():
    """The dish photos' base URL: IMAGES_BASE_URL, else <chat-url>images/ from SSM; None for IMAGES_BASE_URL=none."""
    configured = os.environ.get("IMAGES_BASE_URL")
    if configured == "none":
        return None
    if configured:
        return configured.rstrip("/") + "/"
    ssm = boto3.client("ssm", config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}))
    chat_url = ssm.get_parameter(Name=f"/vegaseats/{ENV_NAME}/chat-url")["Parameter"]["Value"]
    return chat_url.rstrip("/") + "/images/"


def _aws(service):
    """A client from the signer's session; called only with _signer_lock held."""
    return _session.client(service, config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}))


def _photo_signer():
    """The CloudFront signer, or None until a key could be read. The key pair ID and secret version stage come from
    one SSM value, so they always match. Cached for SIGNER_TTL_S."""
    with _signer_lock:
        if time.monotonic() >= _signer["next_read"]:
            try:
                ssm = _aws("ssm")
                key_id, stage = ssm.get_parameter(
                    Name=f"/vegaseats/{ENV_NAME}/photo-signing-key")["Parameter"]["Value"].split()
                secret_arn = ssm.get_parameter(
                    Name=f"/vegaseats/{ENV_NAME}/photo-signing-secret-arn")["Parameter"]["Value"]
                pem = _aws("secretsmanager").get_secret_value(SecretId=secret_arn, VersionStage=stage)["SecretString"]
                key = serialization.load_pem_private_key(pem.encode(), password=None)
            except Exception:
                # A failed refresh keeps the key read before: it still signs until a rotation replaces it.
                log.warning("could not load the photo signing key (%s); trying again in %d s",
                            "keeping the one read before" if _signer["signer"] else "photo links are unsigned",
                            SIGNER_RETRY_S, exc_info=True)
                _signer["next_read"] = time.monotonic() + SIGNER_RETRY_S
                return _signer["signer"]
            # CloudFront signed URLs (canned policy) are RSA-SHA1 signatures; that's CloudFront's scheme, not a choice.
            _signer.update(next_read=time.monotonic() + SIGNER_TTL_S,
                           signer=CloudFrontSigner(key_id, lambda message: key.sign(message, padding.PKCS1v15(),
                                                                                    hashes.SHA1())))
        return _signer["signer"]


def photo_url(base, image):
    """A dish photo's URL, signed when a signer is available, else plain (with a warning)."""
    url = base + image
    if urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1"):
        return url
    signer = _photo_signer()
    if signer is None:
        return url
    today = datetime.datetime.now(datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    expires = today + datetime.timedelta(days=SIGNED_URL_DAYS + 1)
    try:
        return signer.generate_presigned_url(url, date_less_than=expires)
    except Exception:  # e.g. a key that can't sign: one plain photo link, not a failed menu lookup
        log.warning("could not sign the photo URL; it is unsigned", exc_info=True)
        return url


def thumbnail(url):
    """The thumbnail at url as a data: URI, or None if it isn't a reachable small JPEG. A connection error, a timeout or
    a 5xx is tried once more while time is left; a 403 or 404 isn't (it would answer the same)."""
    path = urlsplit(url).path  # logged without the signature
    deadline = time.monotonic() + THUMB_TIMEOUT_S
    for attempt in (1, 2):
        left = deadline - time.monotonic()
        if left <= 0.5:
            break
        try:
            content, status, ctype, cut = _download(url, min(left, THUMB_ATTEMPT_S))
        except Exception as error:  # a thumbnail is optional: the reply then shows the photo's URL
            log.warning("could not fetch the thumbnail %s (attempt %d): %r", path, attempt, error)
            continue
        if status >= 500:
            log.warning("no thumbnail %s: HTTP %s (attempt %d)", path, status, attempt)
            continue
        if status != 200 or ctype != "image/jpeg" or cut or not content:
            # A 404 is expected where the photos have no thumbnails; anything else is worth a warning.
            log.log(logging.INFO if status == 404 else logging.WARNING, "no thumbnail %s: HTTP %s, %s, %d bytes%s",
                    path, status, ctype, len(content), " (cut off)" if cut else "")
            return None
        return "data:image/jpeg;base64," + base64.b64encode(content).decode()
    return None


def _download(url, seconds):
    """GET url within `seconds` in all: (body, status, content type, cut). cut: over THUMB_MAX_BYTES or out of time."""
    # httpx's timeout bounds each phase (connect, each read) on its own; the deadline also bounds the whole body.
    deadline = time.monotonic() + seconds
    with _client.stream("GET", url, timeout=httpx.Timeout(seconds)) as response:
        content, cut = b"", False
        for chunk in response.iter_bytes():
            content += chunk
            if len(content) > THUMB_MAX_BYTES or time.monotonic() > deadline:
                cut = True
                break
        return content, response.status_code, response.headers.get("content-type"), cut
