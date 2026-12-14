"""Tests for authenticated cloud API requests."""

import asyncio
import time
import unittest
from unittest.mock import AsyncMock, call, patch

import aiohttp

from ariston.ariston_api import AristonAPI, ConnectionException
from ariston.const import (
    BsbOperativeMode,
    BsbZoneMode,
    DeviceFeatures,
    DeviceProperties,
    EvoPlantMode,
    LydosPlantMode,
    NuosSplitOperativeMode,
    PlantData,
    ThermostatProperties,
    ZoneAttribute,
)


class FakeResponse:
    def __init__(self, payload=None, status_code=200, content=None):
        self.status_code = status_code
        self.ok = 200 <= status_code < 400
        self._payload = payload
        self.content = content if content is not None else (
            b"response" if payload is not None else b""
        )

    def json(self):
        return self._payload


class FakeAsyncResponse(FakeResponse):
    def __init__(self, payload=None, status_code=200, content=None):
        super().__init__(payload, status_code, content)
        self.status = status_code
        self.content_length = len(self.content)

    async def json(self):
        return self._payload


class FakeAsyncSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return None

    async def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


class FakeAsyncContent:
    def __init__(self, payload):
        self.payload = payload

    async def read(self):
        return self.payload


class FakeAsyncRateLimitedResponse(FakeAsyncResponse):
    def __init__(self, retry_after=None):
        super().__init__(status_code=429, content=b"rate limited")
        self.content = FakeAsyncContent(b"rate limited")
        self.headers = {"Retry-After": retry_after} if retry_after is not None else {}


class AristonAPIRequestTests(unittest.TestCase):
    def test_request_logs_redact_private_values_and_keep_json(self):
        self.longMessage = False
        private_value = "synthetic-private-value"
        redacted = "[REDACTED]"
        path = (
            f"https://basic-user:{private_value}@example.test/api/remote/menuItems/gw-1"
            f"?menuItems=349,348&auth%5Ftoken={private_value}&accountId=account-1"
        )
        params = {"Authorization": private_value, "culture": "en-US"}

        def payload(value, coordinate):
            return {
                "token": value,
                "account": {
                    "email": value,
                    "userName": value,
                    "FirstName": value,
                    "LastName": value,
                    "postalCode": value,
                    "Phone": value,
                    "phoneNumber": value,
                    "mobileNumber": value,
                    "CountryCode": "PT",
                    "CountryBounds": {
                        "neLat": 2,
                        "neLng": 3,
                        "swLat": 0,
                        "swLng": 1,
                        "markerLat": 1,
                        "markerLng": 2,
                    },
                    "loc": {
                        "city": 42,
                        "cityName": value,
                        "adm1Name": value,
                        "adm2Name": value,
                        "postalCode": value,
                        "lat": coordinate,
                        "lng": coordinate,
                    },
                    "accountId": "account-1",
                },
                "items": [
                    {
                        "ar.authToken": value,
                        "Refresh-Token": value,
                        "access_token": value,
                        "password": value,
                        "clientSecret": value,
                        "Set-Cookie": value,
                        "gatewayId": "gw-1",
                        "deviceId": "device-1",
                        "tokenType": "Bearer",
                        "temperatures": [20, 21],
                        "geofenceConfig": {"lat": coordinate, "lng": coordinate},
                    }
                ],
            }

        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                api = AristonAPI("user", "password")
                response = payload(private_value, 9.8125)
                session = FakeAsyncSession(FakeAsyncResponse(response))
                with (
                    self.assertLogs("ariston.ariston_api", level="DEBUG") as logs,
                    patch(
                        "ariston.ariston_api.requests.request",
                        return_value=FakeResponse(response),
                    ) as request,
                    patch(
                        "ariston.ariston_api.aiohttp.ClientSession", return_value=session
                    ),
                ):
                    if is_async:
                        result = asyncio.run(api._async_get(path, params))
                        request_args, request_kwargs = session.calls[0]
                    else:
                        result = api._get(path, params)
                        request_args, request_kwargs = request.call_args

                self.assertTrue(
                    result is response and result == payload(private_value, 9.8125)
                )
                self.assertTrue(
                    request_args[1] == path and request_kwargs["params"] == params
                )
                log_output = "\n".join(logs.output)
                self.assertNotIn(
                    private_value, log_output, "Private value appeared in debug logs"
                )
                self.assertNotIn(
                    "basic-user", log_output, "URL user appeared in debug logs"
                )
                self.assertIn("menuItems=349,348", log_output)
                self.assertIn("accountId=account-1", log_output)
                self.assertIn("auth%5Ftoken=[REDACTED]", log_output)
                self.assertIn("'culture': 'en-US'", log_output)
                self.assertIn(
                    f"Response {payload(redacted, redacted)}",
                    log_output,
                    "The JSON log did not preserve the expected fields and redactions",
                )

    def test_async_http_status_log_redacts_private_url_values(self):
        self.longMessage = False
        private_value = "synthetic-private-value"
        api = AristonAPI("user", "password")
        endpoint = "https://example.test/api/remote/plants/gw-1"
        path = f"{endpoint}?token={private_value}&accountId=account-1"
        session = FakeAsyncSession(FakeAsyncResponse(status_code=404))
        with (
            self.assertLogs("ariston.ariston_api", level="DEBUG") as logs,
            patch("ariston.ariston_api.aiohttp.ClientSession", return_value=session),
        ):
            self.assertIsNone(asyncio.run(api._async_get(path)))

        log_output = "\n".join(logs.output)
        self.assertNotIn(private_value, log_output, "Private URL value appeared in logs")
        self.assertIn(
            f"HTTP 404 for GET {endpoint}?token=[REDACTED]&accountId=account-1",
            log_output,
        )

    def test_async_non_json_response_hides_headers_in_exception(self):
        private_token = "synthetic-private-token"
        private_cookie = "synthetic-private-cookie"
        path = "https://example.test/api/remote/plants"
        error = aiohttp.ContentTypeError(
            request_info=aiohttp.RequestInfo(
                path, "GET", {"ar.authToken": private_token}, path
            ),
            history=(),
            status=200,
            message="Unexpected content type",
            headers={"Set-Cookie": private_cookie},
        )
        response = FakeAsyncResponse(content=b"<html>")
        response.json = AsyncMock(side_effect=error)
        api = AristonAPI("user", "password")
        with patch(
            "ariston.ariston_api.aiohttp.ClientSession",
            return_value=FakeAsyncSession(response),
        ):
            request = api._async_get(path)
            with self.assertRaises(ConnectionException) as raised:
                asyncio.run(request)

        message = str(raised.exception)
        self.assertIn("not JSON", message)
        output = f"{message} {raised.exception!r}"
        self.assertTrue(
            private_token not in output and private_cookie not in output,
            "Private headers appeared in the error",
        )
        self.assertTrue(
            raised.exception.__cause__ is None and raised.exception.__context__ is None,
            "The original error with private headers was retained",
        )

    def test_rate_limit_exception_representation_hides_response_body(self):
        self.longMessage = False
        content = b"synthetic-private-value"
        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                api = AristonAPI("user", "password")
                response = FakeAsyncRateLimitedResponse()
                response.content = FakeAsyncContent(content)
                with (
                    patch(
                        "ariston.ariston_api.requests.request",
                        return_value=FakeResponse(status_code=429, content=content),
                    ),
                    patch(
                        "ariston.ariston_api.aiohttp.ClientSession",
                        return_value=FakeAsyncSession(response),
                    ),
                    self.assertRaises(ConnectionException) as error,
                ):
                    if is_async:
                        asyncio.run(api.async_get_detailed_devices())
                    else:
                        api.get_detailed_devices()

                for message in (str(error.exception), repr(error.exception)):
                    self.assertNotIn(
                        content.decode(), message, "Private body appeared in the error"
                    )
                    self.assertIn("429", message)
                self.assertEqual(
                    error.exception.args[1],
                    content if is_async else content.decode(),
                    "The exception did not retain the original rate-limit response body",
                )
                self.assertGreater(error.exception.retry_after, 0)

    def test_login_token_is_sent_with_followup_request(self):
        api = AristonAPI(
            "user@example.com",
            "password",
            api_url="https://example.test/api/",
            user_agent="test-agent",
        )
        responses = [
            FakeResponse({"token": "session-token"}),
            FakeResponse([{"gw": "gateway-1"}]),
        ]

        with patch(
            "ariston.ariston_api.requests.request", side_effect=responses
        ) as request:
            self.assertTrue(api.connect())
            devices = api.get_detailed_devices()

        self.assertEqual(devices, [{"gw": "gateway-1"}])
        login_call, devices_call = request.call_args_list
        # requests expects seconds: a regression to milliseconds (30000) would
        # let a hung connection block the caller for hours.
        self.assertEqual(login_call.kwargs["timeout"], 30)
        self.assertEqual(devices_call.kwargs["timeout"], 30)
        self.assertEqual(login_call.args[0], "POST")
        self.assertEqual(
            login_call.kwargs["json"],
            {"usr": "user@example.com", "pwd": "password"},
        )
        self.assertEqual(login_call.kwargs["headers"]["User-Agent"], "test-agent")
        self.assertEqual(login_call.kwargs["headers"]["ar.authToken"], "")
        self.assertEqual(devices_call.args[0], "GET")
        self.assertEqual(
            devices_call.args[1], "https://example.test/api/remote/plants"
        )
        self.assertEqual(devices_call.kwargs["headers"]["ar.authToken"], "session-token")

    def test_async_login_token_is_sent_with_followup_request(self):
        api = AristonAPI(
            "user@example.com",
            "password",
            api_url="https://example.test/api/",
            user_agent="test-agent",
        )
        login_session = FakeAsyncSession(
            FakeAsyncResponse({"token": "async-session-token"})
        )
        devices_session = FakeAsyncSession(FakeAsyncResponse([{"gw": "gateway-1"}]))

        async def connect_and_discover():
            self.assertTrue(await api.async_connect())
            return await api.async_get_detailed_devices()

        with patch(
            "ariston.ariston_api.aiohttp.ClientSession",
            side_effect=[login_session, devices_session],
        ) as client_session:
            devices = asyncio.run(connect_and_discover())

        # Every async request must set an explicit total timeout instead of
        # relying on aiohttp's 5 minute default.
        self.assertEqual(client_session.call_count, 2)
        for call in client_session.call_args_list:
            self.assertEqual(call.kwargs["timeout"], aiohttp.ClientTimeout(total=30))

        self.assertEqual(devices, [{"gw": "gateway-1"}])
        self.assertEqual(
            login_session.calls[0][0],
            ("POST", "https://example.test/api/accounts/login"),
        )
        self.assertEqual(
            login_session.calls[0][1]["json"],
            {"usr": "user@example.com", "pwd": "password"},
        )
        self.assertEqual(
            devices_session.calls[0][0],
            ("GET", "https://example.test/api/remote/plants"),
        )
        self.assertEqual(
            devices_session.calls[0][1]["headers"]["ar.authToken"],
            "async-session-token",
        )

    def test_not_found_device_endpoint_returns_empty_list(self):
        api = AristonAPI("user", "password")

        with patch(
            "ariston.ariston_api.requests.request",
            return_value=FakeResponse(status_code=404),
        ):
            self.assertEqual(api.get_detailed_devices(), [])

    def test_expired_token_is_refreshed_and_request_retried(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        responses = [
            FakeResponse(status_code=405),
            FakeResponse({"token": "refreshed-token"}),
            FakeResponse([{"gw": "gateway-1"}]),
        ]

        with patch(
            "ariston.ariston_api.requests.request", side_effect=responses
        ) as request:
            devices = api.get_detailed_devices()

        self.assertEqual(devices, [{"gw": "gateway-1"}])
        self.assertEqual(request.call_count, 3)
        self.assertEqual(
            request.call_args_list[-1].kwargs["headers"]["ar.authToken"],
            "refreshed-token",
        )

    def test_rate_limit_is_reported_as_connection_exception(self):
        api = AristonAPI("user", "password")

        with patch(
            "ariston.ariston_api.requests.request",
            return_value=FakeResponse(status_code=429, content=b"rate limited"),
        ):
            with self.assertRaises(ConnectionException) as error:
                api.get_detailed_devices()

        self.assertEqual(error.exception.args, (429, "rate limited"))

    def test_sync_read_endpoints_return_payloads_and_empty_defaults(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        features = {DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}]}
        endpoints = (
            ("get_detailed_devices", (), "_get", "/remote/plants", [], []),
            ("get_detailed_velis_devices", (), "_get", "/velis/plants", [], []),
            ("get_devices", (), "_get", "/remote/plants/lite", [], []),
            ("get_features_for_device", ("gw-1",), "_get", "/gw-1/features", {}, {}),
            ("get_energy_account", ("gw-1",), "_get", "/energyAccount", {}, {}),
            ("get_consumptions_sequences", ("gw-1", "Dhw"), "_get", "/consSequencesApi8?usages=Dhw", [], []),
            ("get_consumptions_settings", ("gw-1",), "_post", "/getConsumptionsSettings", {}, {}),
            ("get_properties", ("gw-1", features, "en", "metric"), "_post", "/get?umsys=metric", {}, {}),
            ("get_bsb_plant_data", ("gw-1",), "_get", "/gw-1", {}, {}),
            ("get_velis_plant_data", (PlantData.Med, "gw-1"), "_get", "/gw-1", {}, {}),
            ("get_velis_plant_settings", (PlantData.Med, "gw-1"), "_get", "/plantSettings", {}, {}),
            ("get_menu_items", ("gw-1",), "_get", "/gw-1?menuItems=", [], []),
            ("get_thermostat_time_progs", ("gw-1", 2, "metric"), "_get", "/ChZn2?umsys=metric", {}, {}),
            ("get_bus_errors", ("gw-1",), "_get", "gatewayId=gw-1", [], []),
        )
        payload = [{"sample": "value"}]

        for name, args, transport, path_part, nonempty_default, empty_default in endpoints:
            with self.subTest(endpoint=name, response="payload"):
                response = payload if isinstance(nonempty_default, list) else payload[0]
                with patch.object(api, transport, return_value=response) as request:
                    result = getattr(api, name)(*args)
                self.assertEqual(result, response)
                self.assertIn(path_part, request.call_args.args[0])
            with self.subTest(endpoint=name, response="empty"):
                with patch.object(api, transport, return_value=None) as request:
                    result = getattr(api, name)(*args)
                self.assertEqual(result, empty_default)
                self.assertIn(path_part, request.call_args.args[0])

        items = api.get_items(features)
        self.assertTrue(any(item["id"].startswith("Zone") for item in items))

    def test_get_items_includes_device_properties_and_only_visible_zones(self):
        hidden_zone = {ZoneAttribute.NUM: 2, ZoneAttribute.IS_HIDDEN: True}
        features = {
            DeviceFeatures.ZONES: [
                {ZoneAttribute.NUM: 1, ZoneAttribute.IS_HIDDEN: False},
                hidden_zone,
                {ZoneAttribute.NUM: 3},
            ]
        }

        self.assertEqual(
            AristonAPI.get_items(features),
            DeviceProperties.list(0)
            + ThermostatProperties.list(1)
            + ThermostatProperties.list(3),
        )
        self.assertEqual(
            AristonAPI.get_items({DeviceFeatures.ZONES: [hidden_zone]}),
            DeviceProperties.list(0),
        )

    def test_sync_write_endpoints_send_values_to_transport(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        writes = (
            ("set_consumptions_settings", ("gw-1", {"elecCost": 0.2})),
            ("set_property", ("gw-1", 2, {"x": True}, "ZoneDesiredTemp", 20, 19, "metric")),
            ("set_evo_number_of_showers", ("gw-1", 2)),
            ("set_evo_mode", ("gw-1", EvoPlantMode.MANUAL)),
            ("set_lydos_mode", ("gw-1", LydosPlantMode.GREEN)),
            ("set_nuos_mode", ("gw-1", NuosSplitOperativeMode.FAST)),
            ("set_bsb_mode", ("gw-1", BsbOperativeMode.ON)),
            ("set_bsb_zone_mode", ("gw-1", 2, BsbZoneMode.MANUAL, BsbZoneMode.OFF, False)),
            ("set_evo_temperature", ("gw-1", 55)),
            ("set_lydos_temperature", ("gw-1", 54)),
            ("set_nuos_temperature", ("gw-1", 55, 40, 50, 35)),
            ("set_bsb_temperature", ("gw-1", 55, 40, 50, 35)),
            ("set_bsb_zone_temperature", ("gw-1", 2, 22, 18, 21, 17, False)),
            ("set_nous_boost", ("gw-1", True)),
            ("set_evo_eco_mode", ("gw-1", True)),
            ("set_lux_power_option", ("gw-1", False)),
            ("set_velis_power", (PlantData.Med, "gw-1", True)),
            ("set_velis_plant_setting", (PlantData.Med, "gw-1", "setting", 2, 1)),
            ("set_holiday", ("gw-1", "2026-12-31")),
        )
        for name, args in writes:
            with self.subTest(endpoint=name):
                with patch.object(api, "_post") as post:
                    result = getattr(api, name)(*args)
                self.assertIsNone(result)
                post.assert_called_once()
                self.assertIn("gw-1", post.call_args.args[0])

    def test_sync_velis_slp_holiday_endpoint_sends_date_or_clear_value(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        endpoint = "https://example.test/api/velis/slpPlantData/gw-1/holiday"

        for holiday_end_date in ("2026-12-31T00:00:00", None):
            with self.subTest(holiday_end_date=holiday_end_date):
                with patch.object(api, "_post") as post:
                    result = api.set_velis_slp_holiday("gw-1", holiday_end_date)

                self.assertIsNone(result)
                post.assert_called_once_with(endpoint, {"new": holiday_end_date})

    def test_sync_request_empty_response_and_retry_failure_paths(self):
        api = AristonAPI("user", "password")
        request = api._AristonAPI__request

        with patch("ariston.ariston_api.requests.request", return_value=FakeResponse()):
            self.assertIsNone(request("GET", "https://example.test/empty"))

        with patch("ariston.ariston_api.time.sleep") as sleep, patch(
            "ariston.ariston_api.requests.request",
            side_effect=[FakeResponse(status_code=500), FakeResponse({"ok": True})],
        ) as send:
            self.assertEqual(request("GET", "https://example.test/retry"), {"ok": True})
        sleep.assert_called_once_with(5)
        self.assertEqual(send.call_count, 2)

        with patch(
            "ariston.ariston_api.requests.request",
            return_value=FakeResponse(status_code=503),
        ):
            with self.assertRaises(ConnectionException) as error:
                request("GET", "https://example.test/retry-fails", is_retry=True)
        self.assertEqual(error.exception.args, (503,))

        with patch.object(api, "connect", return_value=False), patch(
            "ariston.ariston_api.requests.request",
            return_value=FakeResponse(status_code=405),
        ):
            with self.assertRaisesRegex(ConnectionException, "Login failed"):
                request("GET", "https://example.test/login-retry")

        with patch(
            "ariston.ariston_api.requests.request",
            return_value=FakeResponse(status_code=405),
        ):
            with self.assertRaisesRegex(ConnectionException, "Invalid token"):
                request("GET", "https://example.test/invalid-token", is_retry=True)

    def test_sync_connect_returns_false_and_wraps_transport_errors(self):
        api = AristonAPI("user", "password")
        with patch.object(api, "_post", return_value=None):
            self.assertFalse(api.connect())
        with patch.object(api, "_post", side_effect=RuntimeError("offline")):
            with self.assertRaises(ConnectionException) as error:
                api.connect()
        self.assertIsInstance(error.exception.__cause__, RuntimeError)

    def test_async_connect_returns_false_and_wraps_transport_errors(self):
        api = AristonAPI("user", "password")

        async def exercise():
            with patch.object(api, "_async_post", new=AsyncMock(return_value=None)):
                self.assertFalse(await api.async_connect())
            with patch.object(api, "_async_post", new=AsyncMock(side_effect=RuntimeError("offline"))):
                with self.assertRaises(ConnectionException) as error:
                    await api.async_connect()
            self.assertIsInstance(error.exception.__cause__, RuntimeError)

        asyncio.run(exercise())

    def test_async_read_endpoints_return_payloads_and_empty_defaults(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        features = {DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}]}
        endpoints = (
            ("async_get_detailed_devices", (), "/remote/plants", [], []),
            ("async_get_detailed_velis_devices", (), "/velis/plants", [], []),
            ("async_get_devices", (), "/remote/plants/lite", [], []),
            ("async_get_features_for_device", ("gw-1",), "/gw-1/features", None, None),
            ("async_get_energy_account", ("gw-1",), "/energyAccount", {}, {}),
            ("async_get_consumptions_sequences", ("gw-1", "Dhw"), "/consSequencesApi8?usages=Dhw", [], []),
            ("async_get_consumptions_settings", ("gw-1",), "/getConsumptionsSettings", {}, {}),
            ("async_get_properties", ("gw-1", features, "en", "metric"), "/get?umsys=metric", {}, {}),
            ("async_get_bsb_plant_data", ("gw-1",), "/gw-1", {}, {}),
            ("async_get_velis_plant_data", (PlantData.Med, "gw-1"), "/gw-1", {}, {}),
            ("async_get_velis_plant_settings", (PlantData.Med, "gw-1"), "/plantSettings", {}, {}),
            ("async_get_menu_items", ("gw-1",), "/gw-1?menuItems=", [], []),
            ("async_get_thermostat_time_progs", ("gw-1", 2, "metric"), "/ChZn2?umsys=metric", None, None),
            ("async_get_bus_errors", ("gw-1",), "gatewayId=gw-1", [], []),
        )
        payload = [{"sample": "value"}]

        async def exercise(name, args, response, empty):
            transport = (
                "_async_post"
                if name in {"async_get_consumptions_settings", "async_get_properties"}
                else "_async_get"
            )
            if empty is None:
                expected_nonempty = response
            elif isinstance(empty, list):
                expected_nonempty = response
            else:
                expected_nonempty = response
            for value, expected in ((response, expected_nonempty), (None, empty)):
                with patch.object(api, transport, new=AsyncMock(return_value=value)) as request:
                    result = await getattr(api, name)(*args)
                self.assertEqual(result, expected)
                self.assertIn(next(path for method, method_args, path, _, _ in endpoints if method == name), request.await_args.args[0])

        async def run_all():
            for name, args, _, nonempty_default, empty_default in endpoints:
                response = (
                    {"sample": "value"}
                    if nonempty_default is None or isinstance(empty_default, dict)
                    else payload
                )
                await exercise(name, args, response, empty_default)

        asyncio.run(run_all())

    def test_sync_menu_items_fetch_optional_hybrid_groups_and_split_failures(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        requests = []

        def get(path):
            requested = path.split("menuItems=", 1)[1]
            requests.append(requested)
            if requested == "123,125,115":
                raise ConnectionException(500)
            if requested == "125":
                raise ConnectionException(500)
            return [{"id": int(item_id)} for item_id in requested.split(",")]

        with patch.object(api, "_get", side_effect=get):
            items = api.get_menu_items("gw-1", include_hybrid_items=True)

        self.assertEqual(
            [item["id"] for item in items],
            [124, 119, 123, 115, 349, 348, 337, 340, 341, 127],
        )
        self.assertEqual(
            requests,
            [
                "124,119",
                "123,125,115",
                "123",
                "125",
                "115",
                "349,348",
                "337,340,341",
                "127",
            ],
        )

    def test_async_menu_items_fetch_optional_hybrid_groups_and_split_failures(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        requests = []

        async def get(path, *, retry_on_http_500=True):
            requested = path.split("menuItems=", 1)[1]
            requests.append(requested)
            if requested == "123,125,115":
                raise ConnectionException(500)
            if requested == "125":
                raise ConnectionException(500)
            return [{"id": int(item_id)} for item_id in requested.split(",")]

        async def exercise():
            with patch.object(api, "_async_get", new=AsyncMock(side_effect=get)):
                return await api.async_get_menu_items(
                    "gw-1", include_hybrid_items=True
                )

        items = asyncio.run(exercise())

        self.assertEqual(
            [item["id"] for item in items],
            [124, 119, 123, 115, 349, 348, 337, 340, 341, 127],
        )
        self.assertEqual(
            requests,
            [
                "124,119",
                "123,125,115",
                "123",
                "125",
                "115",
                "349,348",
                "337,340,341",
                "127",
            ],
        )

    def test_menu_items_cache_supported_ids_and_recover_on_500_or_550(self):
        expected = [124, 119, 349, 348, 337, 340, 341]
        discovery = ["124,119", "123,125,115", "349,348", "337,340,341", "127"]
        combined = "124,119,349,348,337,340,341"
        grouped = ["124,119", "349,348", "337,340,341"]
        expected_polls = [
            discovery,
            [combined],
            [combined],  # fails: grouped mode, discovery waits for the next poll
            discovery,
            grouped,
            ["124,119", "349,348"],  # fails: the grouped cache is kept
            grouped,
        ]

        def run_case(is_async, failure_status):
            api = AristonAPI("user", "password", api_url="https://example.test/api/")
            requests = []
            fail_combined = False
            fail_group_once = False

            def handle(path):
                nonlocal fail_group_once
                requested = path.split("menuItems=", 1)[1]
                requests.append(requested)
                if requested in ("123,125,115", "127"):
                    return []
                if fail_combined and requested == combined:
                    raise ConnectionException(failure_status)
                if fail_group_once and requested == "349,348":
                    fail_group_once = False
                    raise ConnectionException(failure_status)
                return [{"id": int(item_id)} for item_id in requested.split(",")]

            async def async_handle(path, *, retry_on_http_500=True):
                return handle(path)

            def poll():
                requests.clear()
                try:
                    if is_async:
                        result = asyncio.run(
                            api.async_get_menu_items("gw-1", include_hybrid_items=True)
                        )
                    else:
                        result = api.get_menu_items("gw-1", include_hybrid_items=True)
                except ConnectionException as error:
                    result = error
                return list(requests), result

            polls = []
            with patch.object(api, "_get", side_effect=handle), patch.object(
                api, "_async_get", new=AsyncMock(side_effect=async_handle)
            ):
                polls.append(poll())
                polls.append(poll())
                fail_combined = True
                polls.append(poll())
                polls.append(poll())
                polls.append(poll())
                self.assertNotIn("gw-1", api._hybrid_menu_items_expires_at)
                fail_group_once = True
                polls.append(poll())
                self.assertEqual(api._hybrid_menu_items["gw-1"], tuple(grouped))
                self.assertIn("gw-1", api._hybrid_menu_items_expires_at)
                polls.append(poll())

            self.assertEqual([sent for sent, _ in polls], expected_polls)
            for index, (_, result) in enumerate(polls):
                if index in (2, 5):
                    self.assertIsInstance(result, ConnectionException)
                    self.assertEqual(result.args[0], failure_status)
                else:
                    self.assertEqual([item["id"] for item in result], expected)
            self.assertIn("gw-1", api._hybrid_menu_grouped_mode)

        for is_async in (False, True):
            for failure_status in (500, 550):
                with self.subTest(is_async=is_async, failure_status=failure_status):
                    run_case(is_async, failure_status)

    def _run_grouped_menu_probe(self, is_async, probe_result):
        """Enter grouped mode, let its period end, then poll three times.

        probe_result is what the combined request does when it is probed: None to
        succeed, an HTTP status to fail with, or "empty" to return no items.
        Returns the API, the requests of each poll and the result of each poll.
        """
        groups = ["123,125,115", "349,348", "337,340,341", "127"]
        combined_query = "124,119," + ",".join(groups)
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        requests = []
        combined_answer = None

        def handle(path):
            requested = path.split("menuItems=", 1)[1]
            requests.append(requested)
            if requested == combined_query and combined_answer == "empty":
                return []
            if requested == combined_query and combined_answer is not None:
                raise ConnectionException(combined_answer)
            return [{"id": int(item_id)} for item_id in requested.split(",")]

        async def async_handle(path, *, retry_on_http_500=True):
            return handle(path)

        def poll():
            requests.clear()
            try:
                if is_async:
                    result = asyncio.run(
                        api.async_get_menu_items("gw-1", include_hybrid_items=True)
                    )
                else:
                    result = api.get_menu_items("gw-1", include_hybrid_items=True)
            except ConnectionException as error:
                result = error
            return list(requests), result

        with patch.object(api, "_get", side_effect=handle), patch.object(
            api, "_async_get", new=AsyncMock(side_effect=async_handle)
        ):
            poll()  # discovery
            combined_answer = 500
            poll()  # combined request fails: grouped mode starts
            sent, _ = poll()
            self.assertEqual(sent, ["124,119", *groups])
            self.assertIn("gw-1", api._hybrid_menu_grouped_mode)

            combined_answer = probe_result
            api._hybrid_menu_grouped_mode["gw-1"] = 0.0  # the period is over
            polls = [poll(), poll(), poll()]

        return api, combined_query, ["124,119", *groups], polls

    def test_grouped_menu_mode_ends_after_a_successful_combined_probe(self):
        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                api, combined_query, _, polls = self._run_grouped_menu_probe(
                    is_async, None
                )
                expected_ids = [int(item_id) for item_id in combined_query.split(",")]
                for sent, result in polls:
                    self.assertEqual(sent, [combined_query])
                    self.assertEqual([item["id"] for item in result], expected_ids)
                self.assertNotIn("gw-1", api._hybrid_menu_grouped_mode)
                self.assertNotIn("gw-1", api._hybrid_menu_combined_queries)

    def test_failed_combined_probe_keeps_the_working_grouped_queries(self):
        # 504 is the regression case: it is not one of the statuses (500/550)
        # that invalidate the menu cache, so nothing would restore the groups.
        for is_async in (False, True):
            for status in (504, 500, 550, 429):
                with self.subTest(is_async=is_async, status=status):
                    api, combined_query, grouped, polls = (
                        self._run_grouped_menu_probe(is_async, status)
                    )
                    expected_ids = [
                        int(item_id) for item_id in combined_query.split(",")
                    ]

                    probe_sent, probe_error = polls[0]
                    self.assertEqual(probe_sent, [combined_query])
                    self.assertIsInstance(probe_error, ConnectionException)
                    self.assertEqual(probe_error.args[0], status)

                    # Later polls use the grouped queries, without a new probe.
                    for sent, result in polls[1:]:
                        self.assertEqual(sent, grouped)
                        self.assertEqual(
                            [item["id"] for item in result], expected_ids
                        )
                    self.assertEqual(api._hybrid_menu_items["gw-1"], tuple(grouped))
                    self.assertGreater(
                        api._hybrid_menu_grouped_mode["gw-1"], time.time()
                    )

    def test_failed_combined_probe_is_followed_by_a_grouped_poll(self):
        # With 30 minutes or more between two polls, every poll is already due
        # for a probe by the clock alone. A persistent 504 on the combined
        # request must still leave every second poll to the grouped queries.
        groups = ["123,125,115", "349,348", "337,340,341", "127"]
        combined_query = "124,119," + ",".join(groups)
        grouped = ["124,119", *groups]
        expected_ids = [int(item_id) for item_id in combined_query.split(",")]

        for is_async in (False, True):
            for minutes_between_polls in (30, 45, 180):
                with self.subTest(
                    is_async=is_async, minutes_between_polls=minutes_between_polls
                ):
                    api = AristonAPI(
                        "user", "password", api_url="https://example.test/api/"
                    )
                    requests = []
                    combined_status = None
                    now = 1_000_000.0

                    def handle(path):
                        requested = path.split("menuItems=", 1)[1]
                        requests.append(requested)
                        if requested == combined_query and combined_status:
                            raise ConnectionException(combined_status)
                        return [
                            {"id": int(item_id)} for item_id in requested.split(",")
                        ]

                    async def async_handle(path, *, retry_on_http_500=True):
                        return handle(path)

                    def poll():
                        requests.clear()
                        try:
                            if is_async:
                                result = asyncio.run(
                                    api.async_get_menu_items(
                                        "gw-1", include_hybrid_items=True
                                    )
                                )
                            else:
                                result = api.get_menu_items(
                                    "gw-1", include_hybrid_items=True
                                )
                        except ConnectionException as error:
                            result = error
                        return list(requests), result

                    with patch.object(api, "_get", side_effect=handle), patch.object(
                        api, "_async_get", new=AsyncMock(side_effect=async_handle)
                    ), patch(
                        "ariston.ariston_api.time.time", side_effect=lambda: now
                    ):
                        poll()  # discovery
                        combined_status = 500
                        poll()  # combined request fails: grouped mode starts
                        combined_status = 504
                        polls = []
                        for _ in range(6):
                            now += minutes_between_polls * 60
                            polls.append(poll())

                    # The first poll after the failure is the grouped discovery.
                    self.assertEqual(polls[0][0], grouped)
                    for index, (sent, result) in enumerate(polls[1:], start=1):
                        if index % 2:
                            self.assertEqual(sent, [combined_query], index)
                            self.assertIsInstance(result, ConnectionException)
                            self.assertEqual(result.args[0], 504)
                        else:
                            self.assertEqual(sent, grouped, index)
                            self.assertEqual(
                                [item["id"] for item in result], expected_ids
                            )
                    self.assertEqual(api._hybrid_menu_items["gw-1"], tuple(grouped))

    def test_empty_combined_probe_keeps_the_working_grouped_queries(self):
        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                api, combined_query, grouped, polls = self._run_grouped_menu_probe(
                    is_async, "empty"
                )
                expected_ids = [int(item_id) for item_id in combined_query.split(",")]
                self.assertEqual(polls[0][0], [combined_query, *grouped])
                for sent, result in polls[1:]:
                    self.assertEqual(sent, grouped)
                for _, result in polls:
                    self.assertEqual([item["id"] for item in result], expected_ids)
                self.assertEqual(api._hybrid_menu_items["gw-1"], tuple(grouped))

    def test_grouped_menu_cache_is_kept_unchanged_on_429(self):
        grouped = ("124,119", "349,348")
        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                api = AristonAPI("user", "password", api_url="https://example.test/api/")
                failure = None

                def handle(path):
                    requested = path.split("menuItems=", 1)[1]
                    if failure is not None and requested in (
                        "124,119,349,348",
                        "349,348",
                    ):
                        raise failure
                    if requested in ("123,125,115", "337,340,341", "127"):
                        return []
                    return [{"id": int(item_id)} for item_id in requested.split(",")]

                async def async_handle(path, *, retry_on_http_500=True):
                    return handle(path)

                def poll():
                    if is_async:
                        return asyncio.run(
                            api.async_get_menu_items("gw-1", include_hybrid_items=True)
                        )
                    return api.get_menu_items("gw-1", include_hybrid_items=True)

                with patch.object(api, "_get", side_effect=handle), patch.object(
                    api, "_async_get", new=AsyncMock(side_effect=async_handle)
                ):
                    poll()  # discovery
                    failure = ConnectionException(500)
                    with self.assertRaises(ConnectionException):
                        poll()  # the combined request fails: grouped mode starts
                    failure = None
                    poll()  # discovery in grouped mode
                    self.assertEqual(api._hybrid_menu_items["gw-1"], grouped)
                    failure = ConnectionException(429, b"Requests are blocked")
                    with self.assertRaises(ConnectionException) as raised:
                        poll()

                self.assertEqual(raised.exception.args[0], 429)
                self.assertEqual(api._hybrid_menu_items["gw-1"], grouped)
                self.assertNotIn("gw-1", api._hybrid_menu_items_expires_at)

    def test_grouped_menu_cache_survives_failed_discovery_after_expiry(self):
        grouped = ("124,119", "349,348")
        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                api = AristonAPI("user", "password", api_url="https://example.test/api/")
                requests = []
                failing = set()

                def handle(path):
                    requested = path.split("menuItems=", 1)[1]
                    requests.append(requested)
                    if requested in failing:
                        raise ConnectionException(550)
                    if requested in ("123,125,115", "337,340,341", "127"):
                        return []
                    return [{"id": int(item_id)} for item_id in requested.split(",")]

                async def async_handle(path, *, retry_on_http_500=True):
                    return handle(path)

                def poll():
                    requests.clear()
                    if is_async:
                        return asyncio.run(
                            api.async_get_menu_items("gw-1", include_hybrid_items=True)
                        )
                    return api.get_menu_items("gw-1", include_hybrid_items=True)

                with patch.object(api, "_get", side_effect=handle), patch.object(
                    api, "_async_get", new=AsyncMock(side_effect=async_handle)
                ):
                    poll()  # discovery
                    failing = {"124,119,349,348"}
                    with self.assertRaises(ConnectionException):
                        poll()  # the combined request fails: grouped mode starts
                    failing = set()
                    poll()  # discovery in grouped mode
                    self.assertEqual(api._hybrid_menu_items["gw-1"], grouped)

                    failing = {"349,348"}  # a persistent 550
                    with self.assertRaises(ConnectionException):
                        poll()
                    api._hybrid_menu_items_expires_at["gw-1"] = 0.0
                    with self.assertRaises(ConnectionException):
                        poll()  # discovery after expiry fails
                    self.assertEqual(
                        requests, ["124,119", "123,125,115", "349,348"]
                    )
                    self.assertEqual(api._hybrid_menu_items["gw-1"], grouped)
                    self.assertGreater(
                        api._hybrid_menu_items_expires_at["gw-1"], time.time()
                    )

                    with self.assertRaises(ConnectionException):
                        poll()  # the kept cache, not another discovery
                    self.assertEqual(requests, list(grouped))

                    failing = set()
                    api._hybrid_menu_items_expires_at["gw-1"] = 0.0
                    poll()  # discovery after expiry succeeds
                    self.assertEqual(api._hybrid_menu_items["gw-1"], grouped)
                    self.assertNotIn("gw-1", api._hybrid_menu_items_expires_at)

    def test_incomplete_menu_discovery_expires_and_recovers_skipped_id(self):
        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                api = AristonAPI("user", "password", api_url="https://example.test/api/")
                fail_125 = True

                def handle(path):
                    requested = path.split("menuItems=", 1)[1]
                    if requested == "123,125,115":
                        raise ConnectionException(500)
                    if fail_125 and requested == "125":
                        raise ConnectionException(500)
                    return [{"id": int(item_id)} for item_id in requested.split(",")]

                if not is_async:
                    with patch.object(api, "_get", side_effect=handle):
                        first = api.get_menu_items("gw-1", include_hybrid_items=True)
                        cached = api.get_menu_items("gw-1", include_hybrid_items=True)
                        self.assertIn("gw-1", api._hybrid_menu_items_expires_at)
                        fail_125 = False
                        api._hybrid_menu_items_expires_at["gw-1"] = 0.0
                        refreshed = api.get_menu_items("gw-1", include_hybrid_items=True)
                else:
                    async def async_handle(path, *, retry_on_http_500=True):
                        return handle(path)

                    async def exercise():
                        nonlocal fail_125
                        with patch.object(api, "_async_get", new=AsyncMock(side_effect=async_handle)):
                            r1 = await api.async_get_menu_items("gw-1", include_hybrid_items=True)
                            r2 = await api.async_get_menu_items("gw-1", include_hybrid_items=True)
                            self.assertIn("gw-1", api._hybrid_menu_items_expires_at)
                            fail_125 = False
                            api._hybrid_menu_items_expires_at["gw-1"] = 0.0
                            r3 = await api.async_get_menu_items("gw-1", include_hybrid_items=True)
                            return r1, r2, r3

                    first, cached, refreshed = asyncio.run(exercise())

                self.assertNotIn(125, [item["id"] for item in first])
                self.assertNotIn(125, [item["id"] for item in cached])
                self.assertIn(125, [item["id"] for item in refreshed])
                self.assertNotIn("gw-1", api._hybrid_menu_items_expires_at)

    def test_async_menu_items_do_not_cache_partial_discovery_on_429(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")

        async def get(path, *, retry_on_http_500=True):
            requested = path.split("menuItems=", 1)[1]
            if requested == "349,348":
                raise ConnectionException(429, b"Requests are blocked")
            return [{"id": int(item_id)} for item_id in requested.split(",")]

        async def exercise():
            with self.assertRaises(ConnectionException):
                await api.async_get_menu_items("gw-1", include_hybrid_items=True)

        with patch.object(api, "_async_get", new=AsyncMock(side_effect=get)):
            asyncio.run(exercise())
        self.assertNotIn("gw-1", api._hybrid_menu_items)

    def test_async_properties_recovers_from_batch_errors_with_small_requests(self):
        scenarios = (
            (
                "HTTP 500",
                ConnectionException(500),
                [{"id": name, "zn": 0} for name in ("A", "B", "PlantMode")],
                [
                    (["A", "B", "PlantMode"], False),
                    (["A", "B"], False),
                    (["PlantMode"], False),
                    (["PlantMode"], True),
                ],
            ),
            (
                "timeout",
                asyncio.TimeoutError(),
                [{"id": name, "zn": 0} for name in ("A", "B", "C")],
                [
                    (["A", "B", "C"], False),
                    (["A", "B"], False),
                    (["C"], False),
                ],
            ),
            (
                "single property",
                ConnectionException(500),
                [{"id": "PlantMode", "zn": 0}],
                [
                    (["PlantMode"], False),
                    (["PlantMode"], True),
                ],
            ),
        )

        for scenario, failure, items, expected_requests in scenarios:
            with self.subTest(scenario=scenario):
                api = AristonAPI("user", "password", api_url="https://example.test/api/")
                features = {DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}]}
                requests = []

                async def post(path, body, **kwargs):
                    requested = [item["id"] for item in body["items"]]
                    requests.append((requested, body["useCache"]))
                    if len(requested) > 2 or (
                        isinstance(failure, ConnectionException)
                        and requested == ["PlantMode"]
                        and not body["useCache"]
                    ):
                        raise failure
                    return {
                        "features": features,
                        "items": [{"id": name} for name in requested],
                    }

                async def exercise():
                    with patch.object(api, "get_items", return_value=items), patch.object(
                        api, "_async_post", new=AsyncMock(side_effect=post)
                    ):
                        return await api.async_get_properties(
                            "gw-1", features, "en", "si"
                        )

                result = asyncio.run(exercise())
                self.assertEqual(
                    [item["id"] for item in result["items"]],
                    [item["id"] for item in items],
                )
                self.assertEqual(result["features"], features)
                self.assertEqual(requests, expected_requests)

    def test_async_properties_splits_failing_chunks_and_retries_cached_single(self):
        api = AristonAPI("user", "password")
        features = {DeviceFeatures.ZONES: []}
        items = [{"id": str(index), "zn": 0} for index in range(12)]
        requests = []

        def respond(_method, _path, *, json, **kwargs):
            requested = json["items"]
            use_cache = json["useCache"]
            requests.append((requested, use_cache))
            if requested in (items, items[:8], items[:4], items[:2]):
                return FakeAsyncResponse(status_code=500)
            if requested == items[1:2] and (
                not use_cache or requests.count((requested, True)) == 1
            ):
                return FakeAsyncResponse(status_code=500)
            return FakeAsyncResponse({"items": json["items"]})

        session = FakeAsyncSession(None)
        with (
            patch.object(api, "get_items", return_value=items),
            patch.object(session, "request", new=AsyncMock(side_effect=respond)),
            patch(
                "ariston.ariston_api.aiohttp.ClientSession", return_value=session
            ) as client,
            patch("ariston.ariston_api.asyncio.sleep", new=AsyncMock()) as sleep,
        ):
            result = asyncio.run(
                api.async_get_properties("gw-1", features, "en", "si")
            )

        self.assertEqual(result, {"features": features, "items": items})
        self.assertEqual(
            (requests, sleep.await_args_list),
            (
                [
                    (items, False),
                    (items[:8], False),
                    (items[:4], False),
                    (items[:2], False),
                    (items[:1], False),
                    (items[1:2], False),
                    (items[1:2], True),
                    (items[1:2], True),
                    (items[2:4], False),
                    (items[4:8], False),
                    (items[8:], False),
                ],
                [call(5)],
            ),
        )
        self.assertEqual(client.call_count, len(requests))
        for request in client.call_args_list:
            self.assertEqual(request.kwargs["timeout"].total, 90)

    def test_async_properties_uses_chunks_after_full_batch_failure(self):
        for size, failure in (
            (34, "persistent HTTP 500"),
            (44, "persistent HTTP 500"),
            (44, "transient HTTP 500"),
            (44, "timeout"),
        ):
            with self.subTest(size=size, failure=failure):
                api = AristonAPI("user", "password")
                features = {DeviceFeatures.ZONES: []}
                items = [{"id": str(index), "zn": 0} for index in range(size)]
                requests = []

                def respond(_method, _path, *, json, **kwargs):
                    requested = json["items"]
                    requests.append((requested, json["useCache"]))
                    if len(requested) > 8:
                        if failure == "timeout":
                            raise asyncio.TimeoutError()
                        if failure == "persistent HTTP 500" or len(requests) == 1:
                            return FakeAsyncResponse(status_code=500)
                    return FakeAsyncResponse({"features": features, "items": requested})

                session = FakeAsyncSession(None)
                with (
                    patch.object(api, "get_items", return_value=items),
                    patch.object(session, "request", new=AsyncMock(side_effect=respond)),
                    patch(
                        "ariston.ariston_api.aiohttp.ClientSession", return_value=session
                    ),
                    patch("ariston.ariston_api.asyncio.sleep", new=AsyncMock()) as sleep,
                ):
                    result = asyncio.run(
                        api.async_get_properties("gw-1", features, "en", "si")
                    )

                self.assertEqual(result, {"features": features, "items": items})
                self.assertEqual(
                    requests,
                    [(items, False)]
                    + [(items[index : index + 8], False) for index in range(0, size, 8)],
                )
                sleep.assert_not_awaited()

    def test_async_properties_stops_on_http_429(self):
        features = {DeviceFeatures.ZONES: []}
        items = [{"id": str(index), "zn": 0} for index in range(24)]
        batches = [items, items[:8], items[8:16], items[16:]]
        for rate_limit_index, retry_after, body_error, expected_cooldown in (
            (0, "10", None, 11),
            (2, "10", None, 11),
            (2, "10", asyncio.TimeoutError, 11),
            (2, "10", aiohttp.ClientPayloadError, 11),
            (2, None, None, 60),
        ):
            with self.subTest(
                rate_limit_index=rate_limit_index,
                retry_after=retry_after,
                body_error=body_error,
            ):
                api = AristonAPI("user", "password")
                requests = []
                now = 100.0

                def respond(method, _path, *, json, **kwargs):
                    self.assertEqual(method, "POST")
                    requested = json["items"]
                    requests.append(requested)
                    if len(requests) - 1 == rate_limit_index:
                        response = FakeAsyncRateLimitedResponse(retry_after)
                        if body_error is not None:
                            response.content.read = AsyncMock(side_effect=body_error)
                        return response
                    if len(requests) == 1:
                        return FakeAsyncResponse(status_code=500)
                    return FakeAsyncResponse({"items": requested})

                async def advance_time(seconds):
                    nonlocal now
                    now += seconds

                session = FakeAsyncSession(None)
                with (
                    patch.object(api, "get_items", return_value=items),
                    patch.object(session, "request", new=AsyncMock(side_effect=respond)),
                    patch(
                        "ariston.ariston_api.aiohttp.ClientSession", return_value=session
                    ),
                    patch("ariston.ariston_api.time.time", side_effect=lambda: now),
                    patch(
                        "ariston.ariston_api.asyncio.sleep",
                        new=AsyncMock(side_effect=advance_time),
                    ) as sleep,
                ):
                    properties = api.async_get_properties("gw-1", features, "en", "si")
                    with self.assertRaises(ConnectionException) as error:
                        asyncio.run(properties)
                    devices = api.async_get_detailed_devices()
                    with self.assertRaises(ConnectionException) as sibling_error:
                        asyncio.run(devices)

                self.assertEqual(
                    error.exception.args, (429, b"" if body_error else b"rate limited")
                )
                self.assertEqual(error.exception.retry_after, expected_cooldown)
                self.assertEqual(sibling_error.exception.args[0], 429)
                self.assertEqual(sibling_error.exception.retry_after, expected_cooldown)
                self.assertEqual(requests, batches[: rate_limit_index + 1])
                sleep.assert_not_awaited()

    def test_async_consumptions_settings_retries_http_500(self):
        api = AristonAPI("user", "password")
        failed = FakeAsyncSession(FakeAsyncResponse(status_code=500))
        result = FakeAsyncSession(FakeAsyncResponse({"elecCost": 0.2}))
        with (
            patch("ariston.ariston_api.aiohttp.ClientSession", side_effect=[failed, result]),
            patch("ariston.ariston_api.asyncio.sleep", new=AsyncMock()) as sleep,
        ):
            self.assertEqual(
                asyncio.run(api.async_get_consumptions_settings("gw-1")),
                {"elecCost": 0.2},
            )

        self.assertEqual(len(failed.calls), 1)
        self.assertEqual(result.calls, failed.calls)
        sleep.assert_awaited_once_with(5)

    def test_async_properties_does_not_hide_persistent_or_other_errors(self):
        api = AristonAPI("user", "password")
        features = {DeviceFeatures.ZONES: []}
        items = [{"id": name, "zn": 0} for name in ("A", "B", "C", "D")]

        def exercise(status):
            session = FakeAsyncSession(FakeAsyncResponse(status_code=status))
            with (
                patch.object(api, "get_items", return_value=items),
                patch("ariston.ariston_api.aiohttp.ClientSession", return_value=session),
                patch("ariston.ariston_api.asyncio.sleep", new=AsyncMock()) as sleep,
                self.assertRaises(ConnectionException) as error,
            ):
                asyncio.run(api.async_get_properties("gw-1", features, "en", "si"))
            bodies = [kwargs["json"] for _, kwargs in session.calls]
            requests = [(body["items"], body["useCache"]) for body in bodies]
            return error.exception, requests, sleep.await_args_list

        with self.assertLogs("ariston.ariston_api", level="DEBUG") as logs:
            server_error, server_calls, server_waits = exercise(500)
        self.assertEqual(server_error.args, (500,))
        self.assertIn("property A also failed with cache", logs.output[-1])
        self.assertTrue(
            any(
                "HTTP 500 for POST" in entry and "/dataItems/" in entry
                for entry in logs.output
            )
        )
        self.assertEqual(
            (server_calls, server_waits),
            (
                [
                    (items, False),
                    (items[:2], False),
                    (items[:1], False),
                    (items[:1], True),
                    (items[:1], True),
                ],
                [call(5)],
            ),
        )

        auth_error, auth_calls, auth_waits = exercise(401)
        self.assertEqual(auth_error.args, (401,))
        self.assertEqual((auth_calls, auth_waits), ([(items, False)] * 2, [call(5)]))

    def test_async_write_endpoints_send_values_to_transport(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        writes = (
            ("async_set_consumptions_settings", ("gw-1", {"elecCost": 0.2})),
            ("async_set_property", ("gw-1", 2, {"x": True}, "ZoneDesiredTemp", 20, 19, "metric")),
            ("async_set_evo_number_of_showers", ("gw-1", 2)),
            ("async_set_evo_mode", ("gw-1", EvoPlantMode.MANUAL)),
            ("async_set_lydos_mode", ("gw-1", LydosPlantMode.GREEN)),
            ("async_set_nuos_mode", ("gw-1", NuosSplitOperativeMode.FAST)),
            ("async_set_bsb_mode", ("gw-1", BsbOperativeMode.ON)),
            ("async_set_bsb_zone_mode", ("gw-1", 2, BsbZoneMode.MANUAL, BsbZoneMode.OFF, False)),
            ("async_set_evo_temperature", ("gw-1", 55)),
            ("async_set_lydos_temperature", ("gw-1", 54)),
            ("async_set_nuos_temperature", ("gw-1", 55, 40, 50, 35)),
            ("async_set_bsb_temperature", ("gw-1", 55, 40, 50, 35)),
            ("async_set_bsb_zone_temperature", ("gw-1", 2, 22, 18, 21, 17, False)),
            ("async_set_nous_boost", ("gw-1", True)),
            ("async_set_evo_eco_mode", ("gw-1", True)),
            ("async_set_lux_power_option", ("gw-1", False)),
            ("async_set_velis_power", (PlantData.Med, "gw-1", True)),
            ("async_set_velis_plant_setting", (PlantData.Med, "gw-1", "setting", 2, 1)),
            ("async_set_holiday", ("gw-1", "2026-12-31")),
        )

        async def run_all():
            for name, args in writes:
                with self.subTest(endpoint=name):
                    with patch.object(api, "_async_post", new=AsyncMock()) as post:
                        result = await getattr(api, name)(*args)
                    self.assertIsNone(result)
                    post.assert_awaited_once()
                    self.assertIn("gw-1", post.await_args.args[0])

        asyncio.run(run_all())

    def test_async_velis_slp_holiday_endpoint_sends_date_or_clear_value(self):
        api = AristonAPI("user", "password", api_url="https://example.test/api/")
        endpoint = "https://example.test/api/velis/slpPlantData/gw-1/holiday"

        async def run_all():
            for holiday_end_date in ("2026-12-31T00:00:00", None):
                with self.subTest(holiday_end_date=holiday_end_date):
                    with patch.object(api, "_async_post", new=AsyncMock()) as post:
                        result = await api.async_set_velis_slp_holiday(
                            "gw-1", holiday_end_date
                        )

                    self.assertIsNone(result)
                    post.assert_awaited_once_with(
                        endpoint, {"new": holiday_end_date}
                    )

        asyncio.run(run_all())

    def test_async_request_empty_response_and_retry_failure_paths(self):
        api = AristonAPI("user", "password")
        request = api._AristonAPI__async_request

        async def exercise():
            with patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                side_effect=[FakeAsyncSession(FakeAsyncResponse())],
            ):
                self.assertIsNone(await request("GET", "https://example.test/empty"))

            with patch("ariston.ariston_api.asyncio.sleep", new=AsyncMock()) as sleep, patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                side_effect=[
                    FakeAsyncSession(FakeAsyncResponse(status_code=500)),
                    FakeAsyncSession(FakeAsyncResponse({"ok": True})),
                ],
            ):
                self.assertEqual(await request("GET", "https://example.test/retry"), {"ok": True})
            sleep.assert_awaited_once_with(5)

            with patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                return_value=FakeAsyncSession(FakeAsyncResponse(status_code=503)),
            ):
                with self.assertRaises(ConnectionException) as error:
                    await request("GET", "https://example.test/retry-fails", is_retry=True)
            self.assertEqual(error.exception.args, (503,))

            with patch.object(api, "async_connect", new=AsyncMock(return_value=False)), patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                return_value=FakeAsyncSession(FakeAsyncResponse(status_code=405)),
            ):
                with self.assertRaisesRegex(ConnectionException, "Login failed"):
                    await request("GET", "https://example.test/login-retry")

            with patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                return_value=FakeAsyncSession(FakeAsyncResponse(status_code=405)),
            ):
                with self.assertRaisesRegex(ConnectionException, "Invalid token"):
                    await request("GET", "https://example.test/invalid-token", is_retry=True)

            with patch.object(api, "async_connect", new=AsyncMock(return_value=True)), patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                side_effect=[
                    FakeAsyncSession(FakeAsyncResponse(status_code=405)),
                    FakeAsyncSession(FakeAsyncResponse({"ok": True})),
                ],
            ):
                self.assertEqual(
                    await request("GET", "https://example.test/refreshed-token"),
                    {"ok": True},
                )

            with patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                return_value=FakeAsyncSession(FakeAsyncResponse(status_code=404)),
            ):
                self.assertIsNone(await request("GET", "https://example.test/not-found"))

            with patch(
                "ariston.ariston_api.aiohttp.ClientSession",
                return_value=FakeAsyncSession(FakeAsyncRateLimitedResponse()),
            ):
                with self.assertRaises(ConnectionException) as error:
                    await request("GET", "https://example.test/rate-limited")
            self.assertEqual(error.exception.args, (429, b"rate limited"))

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
