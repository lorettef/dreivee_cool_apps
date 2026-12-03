from uuid import UUID, uuid4

from django.conf import settings
from django.core import signing
from django.http import JsonResponse
from django.utils.crypto import salted_hmac
from rest_framework.exceptions import NotFound, PermissionDenied

COOKIE = "drivee_demo_owner"
COOKIE_SALT = "voice.demo.owner.v1"
MAX_AGE = 24 * 60 * 60


class DemoOwnerMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        protected = request.path.startswith("/api/demo/") or request.path == "/api/voice/answer/"
        if protected and request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("Origin")
            browser_site = request.headers.get("Sec-Fetch-Site")
            own_origin = f"{request.scheme}://{request.get_host()}"
            if (browser_site == "cross-site" or (browser_site == "same-site" and not origin)
                    or (origin and origin != own_origin and origin not in settings.CSRF_TRUSTED_ORIGINS)):
                return JsonResponse({"detail": "Недопустимый источник запроса."}, status=403)
        response = self.get_response(request)
        if protected and not response.has_header("Cache-Control"):
            response["Cache-Control"] = "no-store"
        owner = getattr(request, "new_demo_owner", None)
        if owner and response.status_code < 400:
            response.set_signed_cookie(COOKIE, str(owner), salt=COOKIE_SALT, max_age=MAX_AGE,
                                       httponly=True, secure=settings.SESSION_COOKIE_SECURE,
                                       samesite="Strict", path="/api/")
        return response


def browser_owner(request, *, create=False):
    request = getattr(request, "_request", request)
    if hasattr(request, "new_demo_owner"):
        return request.new_demo_owner
    try:
        return UUID(request.get_signed_cookie(COOKIE, salt=COOKIE_SALT, max_age=MAX_AGE))
    except (KeyError, ValueError, signing.BadSignature):
        if not create:
            raise NotFound("Смена не найдена.") from None
        request.new_demo_owner = uuid4()
        return request.new_demo_owner


def owned_rides(queryset, request):
    return queryset.filter(owner=browser_owner(request))


def require_owner(ride, owner):
    if owner is None or ride.owner != owner:
        raise NotFound("Смена не найдена.")


def preference_key(owner, profile):
    return UUID(hex=salted_hmac("voice.demo.profile.v1", f"{owner}:{profile}", algorithm="sha256").hexdigest()[:32])


def reject_driver_override(context):
    if context.get("driver_id") is not None:
        raise PermissionDenied("История водителя недоступна.")
