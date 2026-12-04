import base64
import hmac
from ipaddress import ip_address
import json
import os
import time
from uuid import uuid4

from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_http_methods
from redis import Redis, RedisError

from django.conf import settings


LOCAL_ORIGINS = {"localhost": "http://localhost", "localhost:3000": "http://localhost:3000"}
WS_URL = "ws://127.0.0.1:8000/ws/wake/v1"
PUBLIC_ORIGIN = "https://drive-assist.ru"
PUBLIC_WS_URL = "wss://wake.drive-assist.ru:8443/ws/wake/v1"
TTL = 60
SESSION_ID = "wake_session_id"

# Atomically enforce both limits. Rejected requests do not consume either budget.
TAKE_BUDGET = """
for i, key in ipairs(KEYS) do
    local count = tonumber(redis.call('GET', key) or '0')
    if count >= tonumber(ARGV[i * 2 - 1]) then return 0 end
end
for i, key in ipairs(KEYS) do
    if redis.call('INCR', key) == 1 then
        redis.call('EXPIRE', key, ARGV[i * 2])
    end
end
return 1
"""


def encode_part(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=")


def issue(secret, subject):
    now = int(time.time())
    claims = {
        "iss": "drive-assist", "aud": "drivee-wake-word", "sub": subject,
        "iat": now, "exp": now + TTL, "jti": str(uuid4()),
    }
    data = b".".join((
        encode_part(b'{"alg":"HS256","typ":"JWT"}'),
        encode_part(json.dumps(claims, separators=(",", ":")).encode()),
    ))
    return (data + b"." + encode_part(hmac.digest(secret.encode(), data, "sha256"))).decode()


@csrf_exempt  # Production applies CSRF protection explicitly before minting.
@never_cache
@require_http_methods(["GET", "POST"])
def wake_token(request):
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        return JsonResponse({"error": "wake_unavailable"}, status=404)
    secret = os.environ.get("WAKE_JWT_SECRET", "")
    if os.environ.get("DJANGO_PRODUCTION") == "1":
        if len(secret.encode()) < 32:
            return JsonResponse({"error": "wake_unavailable"}, status=404)
        if request.get_host() != "drive-assist.ru" or not request.is_secure():
            return JsonResponse({"error": "origin_denied"}, status=403)
        try:
            address = ip_address(request.headers.get("X-Drivee-Client-IP", ""))
        except ValueError:
            return JsonResponse({"error": "wake_unavailable"}, status=503)
        client_ip = str(getattr(address, "ipv4_mapped", None) or address)
        ip_key = hmac.digest(secret.encode(), client_ip.encode(), "sha256").hex()
        if request.method == "GET":
            if request.headers.get("Sec-Fetch-Site") != "same-origin":
                return JsonResponse({"error": "origin_denied"}, status=403)
            if SESSION_ID not in request.session:
                limited = limit_public(f"drivee:wake:session-create:{ip_key}", limits=(20, 60))
                if limited is not None:
                    return limited
                # The public session ID in the JWT cannot be used as the session cookie.
                request.session[SESSION_ID] = uuid4().hex
                request.session.set_expiry(3600)
            return JsonResponse({"csrf_token": get_token(request)})
        if request.headers.get("Origin") != PUBLIC_ORIGIN:
            return JsonResponse({"error": "origin_denied"}, status=403)
        return issue_public_token(request, secret, ip_key)

    if (
        os.environ.get("WAKE_LOCAL_DEMO") != "1"
        or len(secret.encode()) < 32
    ):
        return JsonResponse({"error": "wake_unavailable"}, status=404)
    host = request.get_host()
    # The local Next.js rewrite forwards the original host separately.
    if host == "backend:8000" and request.headers.get("X-Forwarded-Host") == "localhost:3000":
        host = "localhost:3000"
    if (
        request.headers.get("Origin") != LOCAL_ORIGINS.get(host, "")
        or request.headers.get("Sec-Fetch-Site") != "same-origin"
    ):
        return JsonResponse({"error": "origin_denied"}, status=403)
    if request.method == "GET":
        return JsonResponse({})
    return issue_token(secret, "local-demo", WS_URL, "local")


@csrf_protect
def issue_public_token(request, secret, ip_key):
    subject = request.session.get(SESSION_ID)
    if not subject:
        return JsonResponse({"error": "session_required"}, status=401)
    limited = limit_public(
        f"drivee:wake:session-rate:{subject}", f"drivee:wake:ip-rate:{ip_key}",
        limits=(1, 1, 45, 60),
    )
    if limited is not None:
        return limited
    return JsonResponse({"ws_url": os.environ.get("WAKE_PUBLIC_WS_URL", PUBLIC_WS_URL), "token": issue(secret, subject), "expires_in": TTL})


def limit_public(*keys, limits):
    try:
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=1) as cache:
            if not cache.eval(TAKE_BUDGET, len(keys), *keys, *limits):
                return JsonResponse({"error": "rate_limited"}, status=429)
    except RedisError:
        return JsonResponse({"error": "wake_unavailable"}, status=503)
    return None


def issue_token(secret, subject, ws_url, scope):
    if not 0 < len(subject) <= 128:
        return JsonResponse({"error": "wake_unavailable"}, status=503)
    if settings.VOICE_RATE_LIMITS_ENABLED:
        try:
            with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=1) as cache:
                if not cache.set(f"drivee:wake:{scope}:token-rate:{subject}", "1", nx=True, ex=1):
                    return JsonResponse({"error": "rate_limited"}, status=429)
        except RedisError:
            return JsonResponse({"error": "wake_unavailable"}, status=503)
    return JsonResponse({"ws_url": ws_url, "token": issue(secret, subject), "expires_in": TTL})
