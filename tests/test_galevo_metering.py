"""Tests for the GALEVO metering data read from the Ariston NET web app (R2)."""

from __future__ import annotations

import asyncio
import time
import unittest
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

_LOGIN_HTML = '<input name="__RequestVerificationToken" value="TOKEN123" />'
_METERING_URL = ARISTON_R2_METERING_GET_DATA.format("gw-1")
_FEATURES = {"hasMetering": True}
_DATA = {"isIntensiveLogsActive": False, "asKwhRaw": {"histogramData": []}}
_NO_DATA = ("R2 metering returned no data",)
_NOT_JSON = ("R2 metering returned a non-JSON body (session expired?)",)


def _response(status: int = 200, body: Any = None) -> Mock:
    """requests.Response stand-in; a str body is an HTML page, not JSON."""
    response = Mock(status_code=status, text=body if isinstance(body, str) else "")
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


class _AiohttpResponse:
    """aiohttp response stand-in, also usable as its own context manager."""

    def __init__(self, status: int = 200, body: Any = None) -> None:
        self.status = status
        self._body = body

    async def __aenter__(self) -> _AiohttpResponse:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def text(self) -> str:
        return self._body if isinstance(self._body, str) else ""

    async def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        if isinstance(self._body, str):
            raise aiohttp.ContentTypeError(Mock(real_url=_METERING_URL), ())
        return self._body


class _AiohttpSessions:
    """aiohttp.ClientSession stand-in: GETs return the login page, POSTs are queued."""

    def __init__(self, *posts: _AiohttpResponse) -> None:
        self.opened: list[dict[str, Any]] = []
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self._posts = list(posts)

    def __call__(self, **kwargs: Any) -> _AiohttpSessions:
        self.opened.append(kwargs)
        return self

    async def __aenter__(self) -> _AiohttpSessions:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def get(self, url: str, **kwargs: Any) -> _AiohttpResponse:
        self.requests.append(("GET", url, kwargs))
        return _AiohttpResponse(body=_LOGIN_HTML)

    def post(self, url: str, **kwargs: Any) -> _AiohttpResponse:
        self.requests.append(("POST", url, kwargs))
        return self._posts.pop(0)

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
                },
            )

    def test_logs_in_again_once_when_the_read_fails(self) -> None:
        failures = {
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
        self.assertEqual(error.exception.args, (429,))
        self.assertEqual(session.get.call_count, 1)

        async_api = AristonAPI("user", "pass")
        sessions = _AiohttpSessions(_AiohttpResponse(302), _AiohttpResponse(429))
        with self.assertRaises(ConnectionException) as error:
            self._async_get(async_api, sessions)
        self.assertEqual(error.exception.args, (429,))
        self.assertEqual(sessions.logins, 1)

        # Only the REST API's block window pauses requests; R2 429s leave it alone.
        self.assertEqual((api._blocked_until, async_api._blocked_until), (0.0, 0.0))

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
            {"json": {"features": _FEATURES, "hasCooling": False}},
        )
        metering_session = sessions.opened[-1]
        self.assertEqual(
            metering_session["headers"],
            {"User-Agent": ARISTON_R2_USER_AGENT, "X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(metering_session["timeout"].total, 30)

    def test_async_logs_in_again_once_when_the_read_fails(self) -> None:
        failures = {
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
