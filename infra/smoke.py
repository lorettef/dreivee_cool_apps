import asyncio
import contextlib
import hashlib
import http.client
from http.cookies import SimpleCookie
from uuid import uuid4
import json
import os
import ssl
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus


FRONTEND = "drive-assist.ru"
API = "api.drive-assist.ru"
FRONTEND_ORIGIN = f"https://{FRONTEND}"
TLS_CONTEXT = ssl.create_default_context(cafile=os.environ.get("SMOKE_CA_FILE"))


COOKIES = {}


def request(host, path, *, method="GET", headers=None, https=True, body=None):
    connection = (
        http.client.HTTPSConnection(host, timeout=10, context=TLS_CONTEXT)
        if https else http.client.HTTPConnection(host, timeout=10)
    )
    with contextlib.closing(connection):
        request_headers = dict(headers or {})
        if host in COOKIES and "Cookie" not in request_headers:
            request_headers["Cookie"] = COOKIES[host].output(header="", sep=";").strip()
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        cookies = COOKIES.setdefault(host, SimpleCookie())
        for value in response.headers.get_all("Set-Cookie", []):
            cookies.load(value)
        return response.status, response.headers, response.read()


def check_voice_environment():
    missing = [
        name for name in ("GROQ_API_KEY", "FISH_AUDIO_API_KEY")
        if not os.environ.get(name, "").strip()
    ]
    assert not missing, ("missing Django environment variables", missing)
    from voice.llm_service import configured_model

    assert configured_model(), "missing model credentials in Django"
    print("Django voice configuration present")


def check_http():
    status, _, _ = request(FRONTEND, "/")
    assert status == 200, (status, "frontend homepage")


    for public_frontend, public_api in (
        ("prod2.drive-assist.ru", "api2.drive-assist.ru"),
        ("ru.drive-assist.ru", "api-ru.drive-assist.ru"),
    ):
        status, _, body = request(FRONTEND, "/", headers={"X-Drivee-Public-Host": public_frontend})
        assert status == 200 and f"https://{public_api}".encode() in body
        assert b"https://api.drive-assist.ru" not in body, "public frontend must not use Production 1 API"
        assert f'href="https://{public_frontend}/"'.encode() in body, "public phone link"
        assert f"/drive-assist-{public_frontend.split('.', 1)[0]}-qr.png".encode() in body, "public phone QR code"

    status, headers, _ = request(FRONTEND, "/", https=False)
    assert status in (301, 307, 308) and headers["Location"] == f"{FRONTEND_ORIGIN}/", (
        status, "HTTP to HTTPS redirect"
    )
    status, headers, _ = request(f"www.{FRONTEND}", "/smoke-check?probe=1")
    assert status in (301, 307, 308) and headers["Location"] == (
        f"{FRONTEND_ORIGIN}/smoke-check?probe=1"
    ), (status, "www redirect")

    status, headers, body = request(API, "/api/health/", headers={"X-Forwarded-Proto": "http"})
    assert status == 200 and json.loads(body) == {"status": "ok"}, (status, "API readiness")
    assert "no-store" in headers.get("Cache-Control", ""), "API cache control"

    for origin, allowed in ((FRONTEND_ORIGIN, True), ("https://invalid.example", False)):
        status, headers, _ = request(
            API, "/api/health/", method="OPTIONS",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert status == 200, (status, "CORS preflight")
        assert headers["Access-Control-Allow-Origin"] == (origin if allowed else None), origin

    status, headers, _ = request(
        API, "/api/health/", method="POST", headers={"Origin": FRONTEND_ORIGIN},
    )
    assert status == 405, (status, "health endpoint must reject POST")
    allowed_methods = {method.strip() for method in headers.get("Allow", "").split(",")}
    assert "GET" in allowed_methods and "POST" not in allowed_methods, headers.get("Allow")
    print("HTTPS, www redirect, API readiness, CORS and health HTTP methods OK")



def check_public_demo_scope():
    headers = {"X-Drivee-Public-Demo": "1"}
    status, _, body = request(API, "/api/demo/replay/", headers=headers)
    assert status == 200 and json.loads(body), "public demo catalog"
    status, _, _ = request(API, "/api/demo/replay/?shift_id=9999999", headers=headers)
    assert status == 404, "public demo archive lookup"
    status, _, _ = request(
        API, "/api/demo/replay/", method="POST",
        headers={**headers, "Content-Type": "application/json"},
        body=b'{"shift_id":9999999}',
    )
    assert status == 404, "public demo archive start"

    def command(session, action, revision=0, **terms):
        return request(
            API, "/api/demo/command/", method="POST",
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps({"session": session, "request_id": str(uuid4()), "revision": revision,
                             "action": action, **terms}).encode(),
        )

    archive_id = 990000001
    status, _, body = request(API, f"/api/demo/replay/?shift_id={archive_id}", headers=headers)
    assert status == 200 and json.loads(body)["earnings"] == 850, "synthetic archive lookup"
    status, _, body = request(
        API, "/api/demo/replay/", method="POST",
        headers={**headers, "Content-Type": "application/json"},
        body=json.dumps({"shift_id": archive_id, "manual_feed": False}).encode(),
    )
    assert status == 201, "synthetic archive replay"
    sample = json.loads(body)
    session = sample["session"]
    state = sample["state"]
    assert state["feed_ids"], "synthetic archive feed"
    for action, fields in (
        ("demand_forecast", {"period": 30}), ("demand_plan", {}), ("demand_events", {}),
        ("demand_show", {"value": 21}), ("demand_depart", {"value": 21}),
        ("demand_cancel_route", {"destination_zone": 21}),
    ):
        status, _, body = command(session, action, state["revision"], **fields)
        assert status == 200, action
        state = json.loads(body)["state"]
        assert state["demand"]["action"] == action, action
    status, _, body = command(session, "shift_income", state["revision"])
    assert status == 200 and "850" in json.loads(body)["answer"], "synthetic archive earnings"

    fixture = Path(__file__).parent / "voice" / "shift_samples" / "synthetic-archive"
    if not fixture.is_dir():
        fixture = Path.cwd() / "voice" / "shift_samples" / "synthetic-archive"
    boundary = uuid4().hex
    upload = b"".join(
        (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{name}.csv"\r\n'
         "Content-Type: text/csv\r\n\r\n").encode() + (fixture / f"{name}.csv").read_bytes() + b"\r\n"
        for name in ("orders", "feed_snapshots", "smart_notifications", "zone_distances")
    ) + f"--{boundary}--\r\n".encode()
    upload = upload.replace(f"--{boundary}--".encode(), (f'--{boundary}\r\nContent-Disposition: form-data; name="defer_start"\r\n\r\nfalse\r\n--{boundary}--').encode())
    upload_headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    for public in (False, True):
        status, _, body = request(API, "/api/demo/replay/final/", method="POST",
                                  headers={**upload_headers, **(headers if public else {})}, body=upload)
        assert status == 201, ("CSV upload", status, body)
        sample = json.loads(body)
        status, _, _ = request(API, f'/api/demo/replay/{sample["session"]}/', headers=headers)
        assert status == (200 if public else 404), "CSV visibility"
        status, _, body = command(sample["session"], "demand_plan", sample["state"]["revision"])
        assert status == (200 if public else 404), "CSV map visibility"
        if public:
            assert json.loads(body)["state"]["demand"]["action"] == "demand_plan"

    for action in ("bid", "accept"):
        session = str(uuid4())
        status, _, body = request(API, f"/api/demo/feed/{session}/", method="PUT", headers=headers)
        assert status == 200
        state = json.loads(body)["state"]
        order = state["feed_ids"][0]
        price = state["orders"][order]["fare"]
        status, _, _ = command(session, "earnings_step", state["revision"])
        assert status == 409, "public confirmation requires a pending offer"
        status, _, _ = command(session, "recommend", state["revision"])
        assert status == 403, "public command allowlist"
        status, _, body = command(session, "shift_pause", state["revision"])
        assert status == 200 and json.loads(body)["state"]["work_state"] == "paused"
        state = json.loads(body)["state"]
        status, _, body = command(session, "smart_enable", state["revision"])
        assert status == 200 and json.loads(body)["smart_enabled"]
        state = json.loads(body)["state"]
        assert not state.get("work_state")
        terms = {"value": price + 10} if action == "bid" else {"expected_fare": price}
        status, _, body = command(session, action, state["revision"], order=order, from_feed=True, **terms)
        assert status == 200
        state = json.loads(body)["state"]
        assert state["earnings"]["offer"] == {"order": order, "price": terms.get("value", price)}
        status, _, body = command(session, "earnings_step", state["revision"])
        assert status == 200
        state = json.loads(body)["state"]
        assert state["stage"] == "pickup" and state["order"] == order

        for transition, expected_stage in (("arrive", "waiting"), ("start", "trip")):
            status, _, body = command(session, transition, state["revision"], order=order)
            assert status == 200 and json.loads(body)["state"]["stage"] == expected_stage, transition
            state = json.loads(body)["state"]

        for prompt_action, expected_prompt in (("request_finish", "finish"), ("dismiss_trip_prompt", None),
                                        ("request_finish", "finish")):
            status, _, body = command(session, prompt_action, state["revision"])
            assert status == 200
            state = json.loads(body)["state"]
            assert state["stage"] == "trip" and state.get("trip_prompt") == expected_prompt
        status, _, body = command(session, "finish", state["revision"], order=order)
        assert status == 200
        state = json.loads(body)["state"]
        assert state["stage"] == "completed" and order in state["completed_trips"]
        assert state["completed_fares"][order] == terms.get("value", price)

        rating = {"value": 5} if action == "bid" else {}
        status, _, body = command(session, "rate" if rating else "skip_rating",
                                  state["revision"], order=order, **rating)
        assert status == 200
        state = json.loads(body)["state"]
        assert state["stage"] == "offer" and state["order"] is None
        assert state["ratings"].get(order) == (5 if rating else None)
        status, _, body = command(session, "shift_close", state["revision"])
        assert status == 200
        closed = json.loads(body)
        assert closed["state"]["work_state"] == "ended"
        assert "Смена завершена" in closed["answer"]
        assert closed["state"]["completed_fares"][order] == terms.get("value", price)
        assert state["completed_fares"][order] == terms.get("value", price)


def check_published_audio():
    sample = b"ID3drivee-ci-ready-audio"
    digest = hashlib.sha256(sample).hexdigest()
    path = f"/media/ready/{digest}.mp3"
    status, headers, body = request(API, path)
    assert status == 200 and body == sample
    assert headers["Content-Type"].split(";")[0] == "audio/mpeg"
    status, headers, body = request(API, path, headers={"Range": "bytes=0-2"})
    assert status == 206 and body == b"ID3"
    assert headers["Content-Range"] == f"bytes 0-2/{len(sample)}"
    status, _, _ = request(API, path, method="POST")
    assert status == 404


async def check_websocket():
    url = f"wss://{API}/ws/health/"
    async with connect(url, ssl=TLS_CONTEXT, origin=FRONTEND_ORIGIN, proxy=None) as socket:
        message = await asyncio.wait_for(socket.recv(), timeout=5)
        assert json.loads(message) == {"status": "ok"}, "WebSocket health message"
    try:
        async with connect(url, ssl=TLS_CONTEXT, origin="https://invalid.example", proxy=None):
            raise AssertionError("WebSocket accepted an unapproved Origin")
    except InvalidStatus as error:
        assert error.response.status_code == 403, error.response.status_code
    print("WebSocket upgrade, health message and Origin validation OK")


async def check_guest_wake():
    path = "/api/voice/wake-token/"
    status, headers, body = request(FRONTEND, path, headers={"Sec-Fetch-Site": "same-origin"})
    assert status == 200 and "no-store" in headers.get("Cache-Control", ""), (
        status, "guest session setup"
    )
    cookies = SimpleCookie()
    for header in headers.get_all("Set-Cookie", []):
        cookies.load(header)
    assert {"sessionid", "csrftoken"} <= cookies.keys(), "guest session and CSRF cookies"
    assert cookies["sessionid"]["secure"] and cookies["sessionid"]["httponly"], "session cookie flags"
    post_headers = {
        "Origin": FRONTEND_ORIGIN,
        "Sec-Fetch-Site": "same-origin",
        "Cookie": "; ".join(f"{name}={cookie.value}" for name, cookie in cookies.items()),
    }
    status, _, _ = request(FRONTEND, path, method="POST", headers=post_headers)
    assert status == 403, (status, "CSRF rejection")
    post_headers["X-CSRFToken"] = json.loads(body)["csrf_token"]
    status, headers, body = request(FRONTEND, path, method="POST", headers=post_headers)
    assert status == 200 and "no-store" in headers.get("Cache-Control", ""), (
        status, "guest JWT"
    )
    data = json.loads(body)
    url = "wss://wake.drive-assist.ru:8443/ws/wake/v1"
    assert data.get("ws_url") == url and data.get("expires_in") == 60 and data.get("token")
    if not os.environ.get("SMOKE_CA_FILE"):
        async with connect(url, origin=FRONTEND_ORIGIN, proxy=None, open_timeout=10) as socket:
            await socket.send(json.dumps({"type": "auth", "token": data["token"]}))
            message = await asyncio.wait_for(socket.recv(), timeout=5)
            assert json.loads(message)["type"] == "ready", "Vosk WSS authentication"
    print("Guest session, CSRF and wake JWT checks passed")


if __name__ == "__main__":
    check_voice_environment()
    check_http()
    if os.environ.get("SMOKE_READY_AUDIO"):
        check_published_audio()
    check_public_demo_scope()
    asyncio.run(check_websocket())
    if os.environ.get("WAKE_JWT_SECRET"):
        asyncio.run(check_guest_wake())
