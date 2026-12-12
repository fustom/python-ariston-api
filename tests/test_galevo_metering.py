"""Tests for the GALEVO metering data read from the Ariston NET web app (R2)."""

from __future__ import annotations

import asyncio
import os
import time
import unittest
from datetime import datetime, timezone
from email.utils import formatdate
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import aiohttp

from ariston.ariston_api import AristonAPI, ConnectionException
from ariston.const import (
    ARISTON_R2_LOGIN_PAGE,
    ARISTON_R2_METERING_GET_DATA,
    ARISTON_R2_USER_AGENT,
    CustomDeviceFeatures,
    DeviceAttribute,
    MeteringPeriod,
    MeteringSeries,
    MeteringTab,
)
from ariston.galevo_device import AristonGalevoDevice

_OTHER_API_URL = ("R2 metering is only available with the Ariston NET API URL",)

_LOGIN_HTML = '<input name="__RequestVerificationToken" value="TOKEN123" />'
_METERING_URL = ARISTON_R2_METERING_GET_DATA.format("gw-1")
_FEATURES = {"hasMetering": True}
_DATA = {"isIntensiveLogsActive": False, "asKwhRaw": {"histogramData": []}}
_NO_DATA = ("R2 metering returned no data",)
_NOT_JSON = ("R2 metering returned a non-JSON body (session expired?)",)


def _response(status: int = 200, body: Any = None, headers: Any = None) -> Mock:
    """requests.Response stand-in; a str body is an HTML page, not JSON."""
    text = body if isinstance(body, str) else ""
    response = Mock(
        status_code=status, text=text, content=text.encode(), headers=headers or {}
    )
    if isinstance(body, str):
        response.json.side_effect = ValueError("not JSON")
    else:
        response.json.return_value = body
    return response


def _requests_session(*posts: Mock) -> MagicMock:
    """requests.Session stand-in: GETs return the login page, POSTs are queued."""
    session = MagicMock(headers={})
    session.get.return_value = _response(body=_LOGIN_HTML)
    session.post.side_effect = list(posts)
    return session


def _metering_posts(session: MagicMock) -> list[Any]:
    return [
        call for call in session.post.call_args_list if call.args == (_METERING_URL,)
    ]


_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
)


def _http_dates(seconds_ahead: float) -> dict[str, str]:
    """The three HTTP-date forms of RFC 9110 for a moment from now."""
    when = datetime.fromtimestamp(round(time.time() + seconds_ahead), timezone.utc)
    day, month = _DAYS[when.weekday()], _MONTHS[when.month - 1]
    return {
        "IMF-fixdate": formatdate(when.timestamp(), usegmt=True),
        "rfc850-date": (
            f"{day}, {when.day:02d}-{month}-{when.year % 100:02d} "
            f"{when:%H:%M:%S} GMT"
        ),
        "asctime-date": f"{day[:3]} {month} {when.day:2d} {when:%H:%M:%S} {when.year}",
    }


class _AiohttpResponse:
    """aiohttp response stand-in, also usable as its own context manager."""

    def __init__(self, status: int = 200, body: Any = None, headers: Any = None) -> None:
        self.status = status
        self._body = body
        self.headers = headers or {}

    async def __aenter__(self) -> _AiohttpResponse:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def text(self) -> str:
        return self._body if isinstance(self._body, str) else ""

    async def read(self) -> bytes:
        if isinstance(self._body, Exception):
            raise self._body
        return (await self.text()).encode()

    async def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        if isinstance(self._body, str):
            raise aiohttp.ContentTypeError(Mock(real_url=_METERING_URL), ())
        return self._body


class _HeldAiohttpResponse(_AiohttpResponse):
    """A response that only arrives once the test releases it."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.sent = asyncio.Event()
        self.release = asyncio.Event()

    async def __aenter__(self) -> _AiohttpResponse:
        self.sent.set()
        await self.release.wait()
        return self


def _answer(response: Any) -> _AiohttpResponse:
    """A queued response, or the one a function returns when the request is sent."""
    return response() if callable(response) else response


class _AiohttpSessions:
    """aiohttp.ClientSession stand-in: GETs return the login page, POSTs are queued."""

    def __init__(
        self, *posts: _AiohttpResponse, login_page: Any = None
    ) -> None:
        self.opened: list[dict[str, Any]] = []
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self._posts = list(posts)
        self._login_page = login_page

    def __call__(self, **kwargs: Any) -> _AiohttpSessions:
        self.opened.append(kwargs)
        return self

    async def __aenter__(self) -> _AiohttpSessions:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def get(self, url: str, **kwargs: Any) -> _AiohttpResponse:
        self.requests.append(("GET", url, kwargs))
        return _answer(self._login_page or _AiohttpResponse(body=_LOGIN_HTML))

    def post(self, url: str, **kwargs: Any) -> _AiohttpResponse:
        self.requests.append(("POST", url, kwargs))
        return _answer(self._posts.pop(0))

    @property
    def logins(self) -> int:
        return sum(method == "GET" for method, _, _ in self.requests)


def _row(tab: str, series: str, period: str, *values: Any) -> dict[str, Any]:
    return {
        "tab": tab,
        "series": series,
        "period": period,
        "items": [{"x": str(day), "y": value} for day, value in enumerate(values, 1)],
    }


class MeteringApiTests(unittest.TestCase):
    """AristonAPI.get_metering_data and async_get_metering_data."""

    def _get(self, api: AristonAPI, session: MagicMock, has_cooling=None) -> Any:
        with patch("ariston.ariston_api.requests.Session", return_value=session):
            return api.get_metering_data("gw-1", _FEATURES, has_cooling)

    def _async_get(
        self, api: AristonAPI, sessions: _AiohttpSessions, has_cooling=None
    ) -> Any:
        with patch("ariston.ariston_api.aiohttp.ClientSession", sessions):
            return asyncio.run(
                api.async_get_metering_data("gw-1", _FEATURES, has_cooling)
            )

    def test_logs_in_once_and_posts_what_the_web_app_posts(self) -> None:
        api = AristonAPI("user", "pass")
        ok = {"ok": True, "data": _DATA}
        session = _requests_session(
            _response(302), _response(body=ok), _response(body=ok)
        )

        self.assertEqual(self._get(api, session, True), _DATA)
        self.assertEqual(self._get(api, session, True), _DATA)

        session.get.assert_called_once_with(ARISTON_R2_LOGIN_PAGE)
        login = session.post.call_args_list[0]
        self.assertEqual(login.kwargs["data"]["__RequestVerificationToken"], "TOKEN123")
        metering_posts = _metering_posts(session)
        self.assertEqual(len(metering_posts), 2)
        for post in metering_posts:
            self.assertEqual(
                post.kwargs,
                {
                    "json": {"features": _FEATURES, "hasCooling": True},
                    "headers": {"X-Requested-With": "XMLHttpRequest"},
                    "timeout": 30,
                    "allow_redirects": False,
                },
            )

    def test_logs_in_again_once_when_the_read_fails(self) -> None:
        failures = {
            "302": _response(302),
            "401": _response(401),
            "403": _response(403),
            "login page": _response(body="<html>Login</html>"),
            "not ok": _response(body={"ok": False, "data": _DATA}),
        }
        for name, failure in failures.items():
            with self.subTest(name):
                api = AristonAPI("user", "pass")
                session = _requests_session(
                    _response(302),
                    failure,
                    _response(302),
                    _response(body={"ok": True, "data": _DATA}),
                )

                self.assertEqual(self._get(api, session), _DATA)
                self.assertEqual(session.get.call_count, 2)
                self.assertEqual(len(_metering_posts(session)), 2)

    def test_second_failure_is_raised_without_a_third_login(self) -> None:
        api = AristonAPI("user", "pass")
        session = _requests_session(
            _response(302), _response(403), _response(302), _response(403)
        )

        with self.assertRaises(ConnectionException) as error:
            self._get(api, session)

        self.assertEqual(error.exception.args, (403,))
        self.assertEqual(session.get.call_count, 2)

    def test_rejects_answers_without_metering_data(self) -> None:
        answers = {
            "server error": (_response(500), (500,)),
            "login page": (_response(body="<html>Login</html>"), _NOT_JSON),
            "not ok": (
                _response(body={"ok": False, "data": _DATA, "message": "secret"}),
                _NO_DATA,
            ),
            "no data": (_response(body={"ok": True, "data": None}), _NO_DATA),
            "not an object": (_response(body=[]), _NO_DATA),
        }
        for name, (answer, expected) in answers.items():
            with self.subTest(name):
                api = AristonAPI("user", "pass")
                session = _requests_session(
                    _response(302), answer, _response(302), answer
                )

                with self.assertRaises(ConnectionException) as error:
                    self._get(api, session)

                self.assertEqual(error.exception.args, expected)
                self.assertNotIn("secret", str(error.exception))

    def test_does_not_log_in_again_after_http_429(self) -> None:
        api = AristonAPI("user", "pass")
        session = _requests_session(_response(302), _response(429))
        with self.assertRaises(ConnectionException) as error:
            self._get(api, session)
        self.assertEqual(error.exception.args[0], 429)
        self.assertEqual(session.get.call_count, 1)

        async_api = AristonAPI("user", "pass")
        sessions = _AiohttpSessions(_AiohttpResponse(302), _AiohttpResponse(429))
        with self.assertRaises(ConnectionException) as error:
            self._async_get(async_api, sessions)
        self.assertEqual(error.exception.args[0], 429)
        self.assertEqual(sessions.logins, 1)

        # An R2 429 starts the R2 cooldown and leaves the REST API's block alone.
        self.assertEqual((api._blocked_until, async_api._blocked_until), (0.0, 0.0))
        self.assertGreater(api._r2_blocked_until, time.time())
        self.assertGreater(async_api._r2_blocked_until, time.time())

    def test_http_429_pauses_metering_for_its_retry_after(self) -> None:
        retry_after = {"Retry-After": "120"}
        api = AristonAPI("user", "pass")
        session = _requests_session(_response(302), _response(429, headers=retry_after))
        for _ in range(2):  # the second call is refused without a request
            with self.assertRaises(ConnectionException) as error:
                self._get(api, session)
            self.assertEqual(error.exception.args[0], 429)
            self.assertAlmostEqual(error.exception.retry_after, 120, delta=2)
        self.assertEqual(len(_metering_posts(session)), 1)
        self.assertEqual(session.get.call_count, 1)

        async_api = AristonAPI("user", "pass")
        sessions = _AiohttpSessions(
            _AiohttpResponse(302), _AiohttpResponse(429, headers=retry_after)
        )
        for _ in range(2):
            with self.assertRaises(ConnectionException) as error:
                self._async_get(async_api, sessions)
            self.assertEqual(error.exception.args[0], 429)
            self.assertAlmostEqual(error.exception.retry_after, 120, delta=2)
        self.assertEqual(
            [request[:2] for request in sessions.requests],
            [
                ("GET", ARISTON_R2_LOGIN_PAGE),
                ("POST", ARISTON_R2_LOGIN_PAGE),
                ("POST", _METERING_URL),
            ],
        )

    def test_http_429_without_a_delay_backs_off_until_a_success(self) -> None:
        ok = {"ok": True, "data": _DATA}
        api, async_api = AristonAPI("user", "pass"), AristonAPI("user", "pass")
        session = _requests_session(
            _response(302),
            _response(429),
            _response(429),
            _response(body=ok),
            _response(429),
        )
        sessions = _AiohttpSessions(
            _AiohttpResponse(302),
            _AiohttpResponse(429),
            _AiohttpResponse(429),
            _AiohttpResponse(body=ok),
            _AiohttpResponse(429),
        )
        for client, get in (
            (api, lambda: self._get(api, session)),
            (async_api, lambda: self._async_get(async_api, sessions)),
        ):
            cooldowns = []
            for expect_data in (False, False, True, False):
                client._r2_blocked_until = 0.0  # the previous cooldown is over
                if expect_data:
                    self.assertEqual(get(), _DATA)
                    continue
                with self.assertRaises(ConnectionException) as error:
                    get()
                cooldowns.append(round(error.exception.retry_after))
            self.assertEqual(cooldowns, [60, 120, 60])

    def test_http_429_keeps_the_longest_stated_delay(self) -> None:
        answers = {
            "body": ("Blocked for 300 seconds", {"Retry-After": "120"}),
            "Retry-After": ("Blocked for 30 seconds", {"Retry-After": "300"}),
            "Retry-After date": (
                "Blocked for 30 seconds",
                {"Retry-After": _http_dates(300)["IMF-fixdate"]},
            ),
            "body too large": (
                "Blocked for " + "9" * 400 + " seconds",
                {"Retry-After": "300"},
            ),
        }
        for name, (body, headers) in answers.items():
            with self.subTest(name):
                api = AristonAPI("user", "pass")
                session = _requests_session(
                    _response(302), _response(429, body, headers)
                )
                with self.assertRaises(ConnectionException) as error:
                    self._get(api, session)
                self.assertAlmostEqual(error.exception.retry_after, 300, delta=2)

                async_api = AristonAPI("user", "pass")
                sessions = _AiohttpSessions(
                    _AiohttpResponse(302), _AiohttpResponse(429, body, headers)
                )
                with self.assertRaises(ConnectionException) as error:
                    self._async_get(async_api, sessions)
                self.assertAlmostEqual(error.exception.retry_after, 300, delta=2)

    def test_retry_after_accepts_seconds_and_http_dates(self) -> None:
        waits = {
            "seconds": ("120", 120),
            "seconds with spaces": (" 120 ", 120),
            "zero": ("0", 1),
            "passed date": (_http_dates(-3600)["IMF-fixdate"], 1),
            **{form: (date, 300) for form, date in _http_dates(300).items()},
            # Not a valid Retry-After: back off as if there were none.
            "text": ("soon", 60),
            "negative": ("-5", 60),
            "fraction": ("1.5", 60),
            "non-ASCII digits": ("\u0661\u0662\u0660", 60),
            "too large": ("9" * 400, 60),
            "not text": (120, 60),
        }
        bodies = {
            "body": (b"Blocked for 300 seconds", 300),
            "body too large": (b"Blocked for " + b"9" * 400 + b" seconds", 60),
            "body too long for int()": (
                b"Blocked for " + b"9" * 5000 + b" seconds",
                60,
            ),
        }
        for name, (body, expected) in bodies.items():
            with self.subTest(name):
                api = AristonAPI("user", "pass")
                error = api._r2_rate_limit_exception(body, {})
                self.assertAlmostEqual(error.retry_after, expected, delta=0.9)
        for name, (value, expected) in waits.items():
            with self.subTest(name):
                api = AristonAPI("user", "pass")
                error = api._r2_rate_limit_exception(b"", {"Retry-After": value})
                # Dates have whole seconds, so allow less than one second off.
                self.assertAlmostEqual(error.retry_after, expected, delta=0.9)

    def test_a_later_shorter_http_429_keeps_the_longer_cooldown(self) -> None:
        # Two requests in flight at once can both get a 429.
        api = AristonAPI("user", "pass")
        api._r2_rate_limit_exception(b"", {"Retry-After": "300"})
        error = api._r2_rate_limit_exception(b"", {"Retry-After": "30"})
        self.assertAlmostEqual(error.retry_after, 300, delta=2)
        self.assertAlmostEqual(api._r2_blocked_until - time.time(), 300, delta=2)

    def test_cooldown_started_meanwhile_stops_the_second_login_and_read(self) -> None:
        """Another call's 429, or a REST block, arrives while a read waits."""
        blocks = {
            "R2 429": (
                lambda api: api._r2_rate_limit_exception(b"", {"Retry-After": "300"}),
                300,
            ),
            "REST block": (
                lambda api: setattr(api, "_blocked_until", time.time() + 120),
                120,
            ),
        }
        failures = {"302": 302, "403": 403, "login page": "<html>Login</html>"}
        for (block_name, (block, wait)), (failure_name, failure) in (
            (block, failure) for block in blocks.items() for failure in failures.items()
        ):
            with self.subTest(block=block_name, failure=failure_name):
                api = AristonAPI("user", "pass")
                session = _requests_session()

                def post(url: str, **kwargs: Any) -> Mock:
                    if url == ARISTON_R2_LOGIN_PAGE:
                        return _response(302)
                    block(api)
                    if isinstance(failure, int):
                        return _response(failure)
                    return _response(body=failure)

                session.post.side_effect = post
                with self.assertRaises(ConnectionException) as error:
                    self._get(api, session)
                self.assertEqual(error.exception.args[0], 429)
                self.assertAlmostEqual(error.exception.retry_after, wait, delta=2)
                self.assertEqual(session.get.call_count, 1)
                self.assertEqual(len(_metering_posts(session)), 1)

                async_api = AristonAPI("user", "pass")

                def answer() -> _AiohttpResponse:
                    block(async_api)
                    if isinstance(failure, int):
                        return _AiohttpResponse(failure)
                    return _AiohttpResponse(body=failure)

                sessions = _AiohttpSessions(_AiohttpResponse(302), answer)
                with self.assertRaises(ConnectionException) as error:
                    self._async_get(async_api, sessions)
                self.assertEqual(error.exception.args[0], 429)
                self.assertAlmostEqual(error.exception.retry_after, wait, delta=2)
                self.assertEqual(
                    [request[:2] for request in sessions.requests],
                    [
                        ("GET", ARISTON_R2_LOGIN_PAGE),
                        ("POST", ARISTON_R2_LOGIN_PAGE),
                        ("POST", _METERING_URL),
                    ],
                )

    def test_cooldown_started_during_login_stops_the_login_form(self) -> None:
        api = AristonAPI("user", "pass")
        session = _requests_session()

        def login_page(url: str, **kwargs: Any) -> Mock:
            api._r2_rate_limit_exception(b"", {"Retry-After": "300"})
            return _response(body=_LOGIN_HTML)

        session.get.side_effect = login_page
        with self.assertRaises(ConnectionException) as error:
            self._get(api, session)
        self.assertEqual(error.exception.args[0], 429)
        session.post.assert_not_called()

        async_api = AristonAPI("user", "pass")

        def async_login_page() -> _AiohttpResponse:
            async_api._r2_rate_limit_exception(b"", {"Retry-After": "300"})
            return _AiohttpResponse(body=_LOGIN_HTML)

        sessions = _AiohttpSessions(login_page=async_login_page)
        with self.assertRaises(ConnectionException) as error:
            self._async_get(async_api, sessions)
        self.assertEqual(error.exception.args[0], 429)
        self.assertEqual(
            [request[:2] for request in sessions.requests],
            [("GET", ARISTON_R2_LOGIN_PAGE)],
        )

    def test_async_read_in_flight_stops_after_a_concurrent_429(self) -> None:
        api = AristonAPI("user", "pass")

        async def two_calls() -> tuple[Any, Any, list[tuple[str, str]]]:
            held = _HeldAiohttpResponse(403)
            sessions = _AiohttpSessions(
                _AiohttpResponse(302),
                held,
                _AiohttpResponse(429, headers={"Retry-After": "300"}),
            )
            with patch("ariston.ariston_api.aiohttp.ClientSession", sessions):
                waiting = asyncio.ensure_future(
                    api.async_get_metering_data("gw-1", _FEATURES, None)
                )
                await asyncio.wait_for(held.sent.wait(), 5)  # logged in, read sent
                (limited,) = await asyncio.gather(
                    api.async_get_metering_data("gw-1", _FEATURES, None),
                    return_exceptions=True,
                )
                held.release.set()  # the waiting read is answered with HTTP 403
                (stopped,) = await asyncio.wait_for(
                    asyncio.gather(waiting, return_exceptions=True), 5
                )
            return limited, stopped, [request[:2] for request in sessions.requests]

        limited, stopped, requests = asyncio.run(two_calls())

        for error in (limited, stopped):
            self.assertIsInstance(error, ConnectionException)
            self.assertEqual(error.args[0], 429)
            self.assertAlmostEqual(error.retry_after, 300, delta=2)
        self.assertEqual(
            requests,
            [
                ("GET", ARISTON_R2_LOGIN_PAGE),
                ("POST", ARISTON_R2_LOGIN_PAGE),
                ("POST", _METERING_URL),
                ("POST", _METERING_URL),
            ],
        )

    def test_cooldown_started_during_login_stops_the_read(self) -> None:
        """Another call's 429 arrives while the login form is posted."""
        for retry in (False, True):
            with self.subTest("retry login" if retry else "first login"):
                api = AristonAPI("user", "pass")
                session = _requests_session()
                logins = []

                def post(url: str, **kwargs: Any) -> Mock:
                    if url != ARISTON_R2_LOGIN_PAGE:
                        return _response(403)
                    logins.append(url)
                    if len(logins) == (2 if retry else 1):
                        api._r2_rate_limit_exception(b"", {"Retry-After": "300"})
                    return _response(302)

                session.post.side_effect = post
                with self.assertRaises(ConnectionException) as error:
                    self._get(api, session)
                self.assertEqual(error.exception.args[0], 429)
                self.assertAlmostEqual(error.exception.retry_after, 300, delta=2)
                self.assertEqual(len(_metering_posts(session)), 1 if retry else 0)

                async_api = AristonAPI("user", "pass")

                def login_then_429() -> _AiohttpResponse:
                    async_api._r2_rate_limit_exception(b"", {"Retry-After": "300"})
                    return _AiohttpResponse(302)

                first = [_AiohttpResponse(302), _AiohttpResponse(403)] if retry else []
                sessions = _AiohttpSessions(*first, login_then_429)
                with self.assertRaises(ConnectionException) as error:
                    self._async_get(async_api, sessions)
                self.assertEqual(error.exception.args[0], 429)
                self.assertAlmostEqual(error.exception.retry_after, 300, delta=2)
                metering = [r for r in sessions.requests if r[1] == _METERING_URL]
                self.assertEqual(len(metering), 1 if retry else 0)

    def test_answers_to_reads_in_flight_count_once_in_the_backoff(self) -> None:
        # Bare 429s to requests that were in flight during a cooldown.
        api = AristonAPI("user", "pass")
        waits = [api._r2_rate_limit_exception(b"", {}).retry_after for _ in range(3)]
        self.assertEqual([round(wait) for wait in waits], [60, 60, 60])
        self.assertEqual(api._r2_rate_limit_streak, 1)

        # A read sent before another call's bare 429 is answered during its
        # cooldown: the success keeps the backoff.
        ok = {"ok": True, "data": _DATA}
        api = AristonAPI("user", "pass")
        session = _requests_session()

        def post(url: str, **kwargs: Any) -> Mock:
            if url == ARISTON_R2_LOGIN_PAGE:
                return _response(302)
            api._r2_rate_limit_exception(b"", {})
            return _response(body=ok)

        session.post.side_effect = post
        self.assertEqual(self._get(api, session), _DATA)
        self.assertEqual(api._r2_rate_limit_streak, 1)

        async_api = AristonAPI("user", "pass")

        def answer() -> _AiohttpResponse:
            async_api._r2_rate_limit_exception(b"", {})
            return _AiohttpResponse(body=ok)

        self.assertEqual(
            self._async_get(async_api, _AiohttpSessions(_AiohttpResponse(302), answer)),
            _DATA,
        )
        self.assertEqual(async_api._r2_rate_limit_streak, 1)

    def test_async_http_429_with_a_broken_body_still_pauses_metering(self) -> None:
        retry_after = {"Retry-After": "300"}
        for error_type in (aiohttp.ClientPayloadError, asyncio.TimeoutError):
            limited = _AiohttpResponse(429, error_type("cut off"), retry_after)
            for step, sessions in (
                ("login page", _AiohttpSessions(login_page=limited)),
                ("login form", _AiohttpSessions(limited)),
                ("read", _AiohttpSessions(_AiohttpResponse(302), limited)),
            ):
                with self.subTest(error=error_type.__name__, step=step):
                    async_api = AristonAPI("user", "pass")
                    with self.assertRaises(ConnectionException) as error:
                        self._async_get(async_api, sessions)
                    self.assertEqual(error.exception.args[0], 429)
                    self.assertAlmostEqual(error.exception.retry_after, 300, delta=2)
                    self.assertGreater(async_api._r2_blocked_until, time.time() + 290)

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_retry_after_dates_without_a_zone_are_gmt(self) -> None:
        """asctime and -0000 dates have no zone; HTTP dates are always GMT."""
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "TST-14"}):  # UTC+14, no tz database
            time.tzset()
            dates = _http_dates(300)
            for name, value in (
                ("asctime-date", dates["asctime-date"]),
                ("-0000", dates["IMF-fixdate"].replace("GMT", "-0000")),
            ):
                with self.subTest(name):
                    api = AristonAPI("user", "pass")
                    error = api._r2_rate_limit_exception(b"", {"Retry-After": value})
                    self.assertAlmostEqual(error.retry_after, 300, delta=0.9)

    def test_http_429_on_login_pauses_metering(self) -> None:
        retry_after = {"Retry-After": "30"}
        login_page = _requests_session()
        login_page.get.return_value = _response(429, headers=retry_after)
        login_form = _requests_session(_response(429, headers=retry_after))
        for session in (login_page, login_form):
            api = AristonAPI("user", "pass")
            with self.assertRaises(ConnectionException) as error:
                self._get(api, session)
            self.assertEqual(error.exception.args[0], 429)
            self.assertAlmostEqual(error.exception.retry_after, 30, delta=2)
            self.assertEqual(_metering_posts(session), [])
            self.assertGreater(api._r2_blocked_until, time.time())
            self.assertEqual(api._blocked_until, 0.0)

        for sessions in (
            _AiohttpSessions(login_page=_AiohttpResponse(429, headers=retry_after)),
            _AiohttpSessions(_AiohttpResponse(429, headers=retry_after)),
        ):
            async_api = AristonAPI("user", "pass")
            with self.assertRaises(ConnectionException) as error:
                self._async_get(async_api, sessions)
            self.assertEqual(error.exception.args[0], 429)
            self.assertAlmostEqual(error.exception.retry_after, 30, delta=2)
            self.assertNotIn(("POST", _METERING_URL), [r[:2] for r in sessions.requests])
            self.assertGreater(async_api._r2_blocked_until, time.time())

    def test_refuses_another_api_url_before_any_request(self) -> None:
        # The Nuos setters can log in to the web app with any API URL; the
        # refusal keeps their session.
        for logged_in in (False, True):
            api = AristonAPI("user", "pass", api_url="https://example.com/api/v2/")
            api._AristonAPI__r2_logged_in = logged_in
            requests = (
                lambda: api.get_metering_data("gw-1", _FEATURES, None),
                lambda: asyncio.run(
                    api.async_get_metering_data("gw-1", _FEATURES, None)
                ),
            )

            with patch(
                "ariston.ariston_api.requests.Session"
            ) as requests_session, patch(
                "ariston.ariston_api.aiohttp.ClientSession"
            ) as client_session:
                for request in requests:
                    with self.subTest(logged_in=logged_in):
                        with self.assertRaises(ConnectionException) as error:
                            request()
                        self.assertEqual(error.exception.args, _OTHER_API_URL)
                        self.assertIs(api._AristonAPI__r2_logged_in, logged_in)

            requests_session.assert_not_called()
            client_session.assert_not_called()

    def test_failed_login_is_raised_without_trying_again(self) -> None:
        session = _requests_session(_response(500), _response(500))
        with self.assertRaises(ConnectionException) as error:
            self._get(AristonAPI("user", "pass"), session)
        self.assertEqual(error.exception.args, ("R2 login returned HTTP 500",))
        self.assertEqual(session.post.call_count, 1)

        sessions = _AiohttpSessions(_AiohttpResponse(500), _AiohttpResponse(500))
        with self.assertRaises(ConnectionException) as error:
            self._async_get(AristonAPI("user", "pass"), sessions)
        self.assertEqual(error.exception.args, ("R2 login returned HTTP 500",))
        self.assertEqual(
            [request[:2] for request in sessions.requests],
            [("GET", ARISTON_R2_LOGIN_PAGE), ("POST", ARISTON_R2_LOGIN_PAGE)],
        )

    def test_skips_the_request_while_the_account_is_blocked(self) -> None:
        api = AristonAPI("user", "pass")
        api._blocked_until = time.time() + 60
        requests = (
            lambda: api.get_metering_data("gw-1", _FEATURES, None),
            lambda: asyncio.run(api.async_get_metering_data("gw-1", _FEATURES, None)),
        )

        with patch("ariston.ariston_api.requests.Session") as requests_session, patch(
            "ariston.ariston_api.aiohttp.ClientSession"
        ) as client_session:
            for request in requests:
                with self.assertRaises(ConnectionException) as error:
                    request()
                self.assertEqual(error.exception.args[0], 429)
                self.assertGreater(error.exception.retry_after, 0)

        requests_session.assert_not_called()
        client_session.assert_not_called()

    def test_async_logs_in_once_and_posts_what_the_web_app_posts(self) -> None:
        api = AristonAPI("user", "pass")
        ok = {"ok": True, "data": _DATA}
        sessions = _AiohttpSessions(
            _AiohttpResponse(302), _AiohttpResponse(body=ok), _AiohttpResponse(body=ok)
        )

        self.assertEqual(self._async_get(api, sessions, False), _DATA)
        self.assertEqual(self._async_get(api, sessions, False), _DATA)

        self.assertEqual(
            [request[:2] for request in sessions.requests],
            [
                ("GET", ARISTON_R2_LOGIN_PAGE),
                ("POST", ARISTON_R2_LOGIN_PAGE),
                ("POST", _METERING_URL),
                ("POST", _METERING_URL),
            ],
        )
        self.assertEqual(
            sessions.requests[-1][2],
            {
                "json": {"features": _FEATURES, "hasCooling": False},
                "allow_redirects": False,
            },
        )
        metering_session = sessions.opened[-1]
        self.assertEqual(
            metering_session["headers"],
            {"User-Agent": ARISTON_R2_USER_AGENT, "X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(metering_session["timeout"].total, 30)

    def test_async_logs_in_again_once_when_the_read_fails(self) -> None:
        failures = {
            "302": _AiohttpResponse(302),
            "401": _AiohttpResponse(401),
            "403": _AiohttpResponse(403),
            "login page": _AiohttpResponse(body="<html>Login</html>"),
            "not ok": _AiohttpResponse(body={"ok": False, "data": _DATA}),
        }
        for name, failure in failures.items():
            with self.subTest(name):
                api = AristonAPI("user", "pass")
                sessions = _AiohttpSessions(
                    _AiohttpResponse(302),
                    failure,
                    _AiohttpResponse(302),
                    _AiohttpResponse(body={"ok": True, "data": _DATA}),
                )

                self.assertEqual(self._async_get(api, sessions), _DATA)
                self.assertEqual(sessions.logins, 2)

    def test_async_rejects_answers_without_metering_data(self) -> None:
        answers = {
            "401": (_AiohttpResponse(401), (401,)),
            "login page": (_AiohttpResponse(body="<html>Login</html>"), _NOT_JSON),
            "broken JSON": (
                _AiohttpResponse(body=ValueError("Expecting value")),
                _NOT_JSON,
            ),
            "not ok": (_AiohttpResponse(body={"ok": False, "data": _DATA}), _NO_DATA),
        }
        for name, (answer, expected) in answers.items():
            with self.subTest(name):
                sessions = _AiohttpSessions(
                    _AiohttpResponse(302), answer, _AiohttpResponse(302), answer
                )

                with self.assertRaises(ConnectionException) as error:
                    self._async_get(AristonAPI("user", "pass"), sessions)

                self.assertEqual(error.exception.args, expected)

    def test_async_non_json_answer_keeps_no_response_headers(self) -> None:
        login_page = _AiohttpResponse(body="<html>Login</html>")
        sessions = _AiohttpSessions(
            _AiohttpResponse(302), login_page, _AiohttpResponse(302), login_page
        )
        with self.assertRaises(ConnectionException) as error:
            self._async_get(AristonAPI("user", "pass"), sessions)

        chain, cause = [], error.exception
        while cause is not None:
            chain.append(cause)
            cause = cause.__cause__ or cause.__context__
        self.assertEqual(error.exception.args, _NOT_JSON)
        self.assertFalse(
            any(isinstance(item, aiohttp.ClientResponseError) for item in chain)
        )


class GalevoMeteringTests(unittest.TestCase):
    """AristonGalevoDevice metering update and totals."""

    def make_device(self) -> AristonGalevoDevice:
        return AristonGalevoDevice(Mock(), {DeviceAttribute.GW: "gw-1"})

    def test_metering_names_match_the_web_app(self) -> None:
        self.assertEqual(
            [tab.value for tab in MeteringTab],
            ["ConsumedElectricity", "ProducedEnergy"],
        )
        self.assertEqual(
            [series.value for series in MeteringSeries], ["Heating", "Dhw", "Cooling"]
        )
        self.assertEqual(
            [period.value for period in MeteringPeriod],
            [
                "CurrentDay",
                "PreviousDay",
                "CurrentMonth",
                "PreviousMonth",
                "CurrentYear",
                "PreviousYear",
            ],
        )

    def test_update_metering_sends_the_features_and_cooling_capability(self) -> None:
        device = self.make_device()
        device.custom_features[CustomDeviceFeatures.HAS_COOLING] = True
        device.api.get_features_for_device.return_value = _FEATURES
        device.api.get_metering_data.return_value = _DATA

        device.update_metering()
        device.update_metering()

        device.api.get_features_for_device.assert_called_once_with("gw-1")
        device.api.get_metering_data.assert_called_with("gw-1", _FEATURES, True)
        self.assertEqual(device.metering_data, _DATA)

    def test_async_update_metering_fetches_missing_features_first(self) -> None:
        device = self.make_device()
        device.custom_features[CustomDeviceFeatures.HAS_COOLING] = False
        device.api.async_get_features_for_device = AsyncMock(return_value=_FEATURES)
        device.api.async_get_metering_data = AsyncMock(return_value=_DATA)

        asyncio.run(device.async_update_metering())

        device.api.async_get_metering_data.assert_awaited_once_with(
            "gw-1", _FEATURES, False
        )
        self.assertEqual(device.metering_data, _DATA)

    def test_get_metering_total_sums_the_raw_kwh_of_one_row(self) -> None:
        device = self.make_device()
        produced = (MeteringTab.PRODUCED_ENERGY, MeteringSeries.HEATING)
        device.metering_data = {
            "isIntensiveLogsActive": False,
            "asKwh": {
                "histogramData": [_row(*produced, MeteringPeriod.PREVIOUS_DAY, 9, 9)]
            },
            "asKwhRaw": {
                "histogramData": [
                    _row(*produced, MeteringPeriod.CURRENT_DAY, 50.0),
                    _row(
                        MeteringTab.PRODUCED_ENERGY,
                        MeteringSeries.DHW,
                        MeteringPeriod.PREVIOUS_DAY,
                        7.0,
                    ),
                    _row(
                        MeteringTab.CONSUMED_ELECTRICITY,
                        MeteringSeries.HEATING,
                        MeteringPeriod.PREVIOUS_DAY,
                        1.5,
                    ),
                    _row(*produced, MeteringPeriod.PREVIOUS_DAY, 0.1, 0.2, 0, None),
                ]
            },
        }

        totals = {
            produced: 0.3,
            (MeteringTab.PRODUCED_ENERGY, MeteringSeries.DHW): 7.0,
            (MeteringTab.CONSUMED_ELECTRICITY, MeteringSeries.HEATING): 1.5,
        }
        for (tab, series), total in totals.items():
            with self.subTest(tab=tab, series=series):
                self.assertEqual(
                    device.get_metering_total(tab, series, MeteringPeriod.PREVIOUS_DAY),
                    total,
                )

    def test_get_metering_total_is_none_without_values(self) -> None:
        device = self.make_device()
        key = (
            MeteringTab.PRODUCED_ENERGY,
            MeteringSeries.COOLING,
            MeteringPeriod.PREVIOUS_DAY,
        )
        cases = {
            "no data": {},
            "no row": {"asKwhRaw": {"histogramData": []}},
            "only nulls": {"asKwhRaw": {"histogramData": [_row(*key, None, None)]}},
            "not numbers": {"asKwhRaw": {"histogramData": [_row(*key, "2.0")]}},
            "intensive logs": {
                "isIntensiveLogsActive": True,
                "asKwhRaw": {"histogramData": [_row(*key, 4.0)]},
            },
        }
        for name, data in cases.items():
            with self.subTest(name):
                device.metering_data = data
                self.assertIsNone(device.get_metering_total(*key))


if __name__ == "__main__":
    unittest.main()
