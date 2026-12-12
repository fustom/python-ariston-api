"""Ariston API"""

from __future__ import annotations

import logging
import math
import re
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, NoReturn, Optional
from urllib.parse import unquote_plus, urlsplit

import asyncio
import aiohttp
import requests

from .const import (
    ARISTON_API_URL,
    ARISTON_USER_AGENT,
    ARISTON_BSB_ZONES,
    ARISTON_BUS_ERRORS,
    ARISTON_DATA_ITEMS,
    ARISTON_LITE,
    ARISTON_LOGIN,
    ARISTON_PLANTS,
    ARISTON_REMOTE,
    ARISTON_REPORTS,
    ARISTON_TIME_PROGS,
    ARISTON_VELIS,
    ARISTON_MENU_ITEMS,
    ARISTON_R2_BASE_URL,
    ARISTON_R2_HOME,
    ARISTON_R2_LOGIN_PAGE,
    ARISTON_R2_METERING_GET_DATA,
    ARISTON_R2_SLP_GET_DATA,
    ARISTON_R2_SLP_SET_DATA,
    ARISTON_R2_USER_AGENT,
    BsbOperativeMode,
    BsbZoneMode,
    DeviceFeatures,
    DeviceProperties,
    LydosPlantMode,
    NuosSplitOperativeMode,
    NuosSplitPlantMode,
    PlantData,
    ThermostatProperties,
    WaterHeaterMode,
    ZoneAttribute,
    MenuItemNames,
)

_LOGGER = logging.getLogger(__name__)

_RATE_LIMIT_RE = re.compile(rb"blocked for (\d+) seconds", re.IGNORECASE)
_RATE_LIMIT_WAIT_LOG = "Rate limited (429) for %s seconds; waiting it out"
_UNPARSABLE_COOLDOWN_BASE_SECONDS = 60
_UNPARSABLE_COOLDOWN_MAX_SECONDS = 600
_INCOMPLETE_MENU_CACHE_TTL_SECONDS = 3600
_PROPERTY_FALLBACK_CHUNK_SIZE = 8
_R2_GETDATA_NO_PLANT_DATA = "R2 GetData returned no plant data (session expired?)"
_R2_SETDATA_NON_JSON = "R2 SetData returned a non-JSON body (session expired?)"
_R2_METERING_NON_JSON = "R2 metering returned a non-JSON body (session expired?)"
_LOG_REDACTION = "[REDACTED]"
_LOG_FIELD_SEPARATOR = re.compile(r"[^a-z0-9]")
_PRIVATE_LOG_FIELDS = frozenset(
    {
        "accesstoken",
        "accountemail",
        "accountusername",
        "adm1name",
        "adm2name",
        "antiforgerytoken",
        "apikey",
        "arauthtoken",
        "authorization",
        "authtoken",
        "cityname",
        "clientsecret",
        "cookie",
        "cookies",
        "csrftoken",
        "email",
        "emailaddress",
        "firstname",
        "idtoken",
        "lastname",
        "lat",
        "lng",
        "mobilenumber",
        "passwd",
        "password",
        "phone",
        "phonenumber",
        "postalcode",
        "proxyauthorization",
        "pwd",
        "refreshtoken",
        "requestverificationtoken",
        "secret",
        "sessionid",
        "sessiontoken",
        "setcookie",
        "token",
        "useremail",
        "username",
        "usr",
        "xcsrftoken",
        "xxsrftoken",
        "xsrftoken",
    }
)


def _is_private_log_field(key: str) -> bool:
    """Recognize private fields across common spellings and separators."""
    return _LOG_FIELD_SEPARATOR.sub("", key.lower()) in _PRIVATE_LOG_FIELDS


def _redact_log_data(value: Any) -> Any:
    """Copy JSON for logs and error messages while masking private values."""
    if isinstance(value, dict):
        return {
            key: (
                _LOG_REDACTION
                if isinstance(key, str) and _is_private_log_field(key)
                else _redact_log_data(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_log_data(item) for item in value]
    return value


def _redact_log_url(path: str) -> str:
    """Mask URL credentials without changing diagnostic endpoint or query values."""
    try:
        parts = urlsplit(path)
    except ValueError:
        return "[invalid URL]"

    query = []
    for parameter in parts.query.split("&"):
        key, separator, _ = parameter.partition("=")
        if separator and _is_private_log_field(unquote_plus(key)):
            parameter = f"{key}={_LOG_REDACTION}"
        query.append(parameter)
    return parts._replace(
        netloc=parts.netloc.rsplit("@", 1)[-1],
        query="&".join(query),
        fragment="",
    ).geturl()


def _log_request(method: str, path: str, params: Optional[dict[str, Any]]) -> None:
    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug(
            "Request method %s, path: %s, params: %s",
            method,
            _redact_log_url(path),
            _redact_log_data(params),
        )


def _log_response_json(value: Any) -> None:
    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug("Response %s", _redact_log_data(value))


def _parse_block_seconds(content: bytes) -> Optional[int]:
    """Extract the block duration in seconds from a 429 response body."""
    match = _RATE_LIMIT_RE.search(content)
    if match is None:
        return None
    return int(match.group(1))


def _parse_retry_after_seconds(headers: Any) -> Optional[int]:
    """Extract an integer Retry-After delay in seconds from response headers."""
    if not headers or not hasattr(headers, "get"):
        return None
    raw = headers.get("Retry-After")
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if raw.isdigit():
        return max(1, int(raw))
    return None


def _parse_retry_after_delay(headers: Any, now: float) -> Optional[float]:
    """Return the Retry-After wait in seconds, given as seconds or as a date.

    RFC 9110 allows both forms. A date that has already passed means no wait.
    """
    if not headers or not hasattr(headers, "get"):
        return None
    raw = headers.get("Retry-After")
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if raw.isascii() and raw.isdigit():
        seconds = float(raw)
        return seconds if math.isfinite(seconds) else None
    try:
        retry_at = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if retry_at.tzinfo is None:
        # An asctime date has no zone; HTTP dates are always in GMT.
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    return max(0.0, retry_at.timestamp() - now)


def _parse_block_delay(content: bytes) -> Optional[float]:
    """Return the "blocked for N seconds" wait of a 429 body in seconds.

    Unlike _parse_block_seconds, a number too large to use counts as no wait,
    so adding it to the clock cannot fail.
    """
    match = _RATE_LIMIT_RE.search(content)
    if match is None:
        return None
    seconds = float(match.group(1))
    return seconds if math.isfinite(seconds) else None


def _unparsable_cooldown_seconds(streak: int) -> int:
    """Return the cooldown for the n-th 429 in a row without a parsable delay."""
    return min(
        _UNPARSABLE_COOLDOWN_MAX_SECONDS,
        _UNPARSABLE_COOLDOWN_BASE_SECONDS * (2 ** min(streak - 1, 4)),
    )


def _origin(url: str) -> tuple[str, str]:
    """Return the lowercased scheme and host of a URL."""
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


def _raise_unless_http_500(error: ConnectionException) -> None:
    """Re-raise ConnectionException unless its status code is HTTP 500."""
    if error.args[:1] != (500,):
        raise error


def _record_menu_item_response(
    additional_items: list[dict[str, Any]],
    group_ids: list[int],
    group_queries: list[str],
    menu_item: MenuItemNames,
    item_response: list[dict[str, Any]] | None,
) -> None:
    """Collect a single split menu-item payload into the current group results."""
    if item_response:
        additional_items.extend(item_response)
        group_ids.extend(_collect_menu_item_ids(item_response, (menu_item,)))
        group_queries.append(str(menu_item.value))


def _record_menu_group_result(
    items: list[dict[str, Any]],
    discovered_ids: list[int],
    working_queries: list[str],
    additional_items: list[dict[str, Any]],
    group_ids: list[int],
    group_queries: list[str],
) -> None:
    """Append discovered menu-group items and queries when non-empty."""
    if additional_items:
        items.extend(additional_items)
        discovered_ids.extend(group_ids)
        working_queries.extend(group_queries)


def _collect_menu_item_ids(
    items: list[Any], fallback_group: tuple[MenuItemNames, ...] | None = None
) -> list[int]:
    """Extract integer item IDs from a menu-items payload."""
    found = [
        item["id"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("id"), int)
    ]
    if found or not items or fallback_group is None:
        return found
    return [menu_item.value for menu_item in fallback_group]


def _menu_items_path(api_url: str, gw_id: str, menu_items_query: str) -> str:
    """Build the menuItems endpoint URL for a gateway and comma-joined IDs."""
    return f"{api_url}{ARISTON_MENU_ITEMS}/{gw_id}?menuItems={menu_items_query}"


class ConnectionException(Exception):
    """When can not connect to Ariston cloud"""

    def __init__(self, *args: Any, retry_after: Optional[float] = None) -> None:
        """Initialize the connection exception with optional rate-limit delay."""
        super().__init__(*args)
        self.retry_after = retry_after

    def __str__(self) -> str:
        if self.args[:1] == (429,):
            return "Rate limited (HTTP 429)"
        return super().__str__()

    def __repr__(self) -> str:
        if self.args[:1] == (429,):
            return f"{type(self).__name__}(429)"
        return super().__repr__()


async def _async_read_response_json(
    response: aiohttp.ClientResponse, error_message: str
) -> Any:
    """Translate a content type error without keeping either set of headers."""
    try:
        return await response.json()
    except aiohttp.ContentTypeError:
        # Raise outside the handler so the error does not retain the headers.
        pass
    raise ConnectionException(error_message)


async def _async_read_rate_limit_body(response: aiohttp.ClientResponse) -> bytes:
    """Read a 429 body. If the read fails, the headers alone set the wait."""
    try:
        return await response.read()
    except (asyncio.TimeoutError, aiohttp.ClientError):
        return b""


class AristonAPI:
    """Ariston API class"""

    def __init__(
        self,
        username: str,
        password: str,
        api_url: str = ARISTON_API_URL,
        user_agent: str = ARISTON_USER_AGENT,
    ) -> None:
        """Constructor for Ariston API."""
        self.__username = username
        self.__password = password
        self.__api_url = api_url
        self.__token = ""
        self.__user_agent = user_agent
        # Web-app (R2) cookie session; created lazily (aiohttp.CookieJar
        # needs a running event loop) and logged in on first use.
        self.__r2_cookies: Optional[aiohttp.CookieJar] = None
        self.__r2_logged_in = False
        # Per-instance 429 block window: instances for different accounts or
        # API URLs must not silence each other; the three coordinators for
        # one account still share one API instance.
        self._blocked_until = 0.0
        self._rate_limit_streak = 0
        self._rate_limit_retry_epoch = 0
        self._rate_limit_retry_in_flight = False
        # The R2 web app's own 429 cooldown. Nothing shows that it shares the
        # REST API's rate limit, so an R2 429 leaves the REST block alone.
        self._r2_blocked_until = 0.0
        self._r2_rate_limit_streak = 0
        # Cached menu item query strings per gateway once hybrid discovery succeeds.
        self._hybrid_menu_items: dict[str, tuple[str, ...]] = {}
        self._hybrid_menu_grouped_mode: set[str] = set()
        self._hybrid_menu_items_expires_at: dict[str, float] = {}
        # Sync (requests) R2 web-app session; created lazily on first use.
        self.__r2_requests_session: Optional[requests.Session] = None

    def _rate_limit_exception(self, payload: Any) -> ConnectionException:
        """Build a 429 ConnectionException carrying the remaining block delay."""
        remaining = self._blocked_until - time.time()
        return ConnectionException(
            429,
            payload,
            retry_after=remaining if remaining > 0 else None,
        )

    def _bump_rate_limit_cooldown(self, now: Optional[float] = None) -> None:
        """Advance unparsable-429 streak and extend the shared block window."""
        current_time = time.time() if now is None else now
        self._rate_limit_streak += 1
        cooldown = min(
            _UNPARSABLE_COOLDOWN_MAX_SECONDS,
            _UNPARSABLE_COOLDOWN_BASE_SECONDS
            * (2 ** min(self._rate_limit_streak - 1, 4)),
        )
        _LOGGER.warning(
            "Rate limited (429) without parsable block duration (streak %s); "
            "cooling down for %s seconds",
            self._rate_limit_streak,
            cooldown,
        )
        self._blocked_until = max(self._blocked_until, current_time + cooldown)

    def _prepare_rate_limit_retry(
        self,
        content: bytes,
        headers: Any,
        is_retry: bool,
        *,
        retry_on_http_429: bool = True,
    ) -> Optional[tuple[int, int]]:
        """Update rate-limit state and return the wait and epoch for a retry."""
        now = time.time()
        parsed = _parse_block_seconds(content)
        if parsed is None:
            parsed = _parse_retry_after_seconds(headers)

        if parsed is None:
            if now >= self._blocked_until:
                self._bump_rate_limit_cooldown(now)
            return None

        wait_seconds = parsed + 1
        self._blocked_until = max(self._blocked_until, now + wait_seconds)
        if not retry_on_http_429:
            _LOGGER.warning(
                "Rate limited (429); cooling down for %s seconds", wait_seconds
            )
            return None
        _LOGGER.warning(_RATE_LIMIT_WAIT_LOG, wait_seconds)
        if is_retry or self._rate_limit_retry_in_flight:
            return None

        return (math.ceil(self._blocked_until - now), self._rate_limit_retry_epoch)

    def _claim_rate_limit_retry(self, epoch: int) -> bool:
        """Claim the single post-sleep retry once the shared deadline has elapsed."""
        if (
            self._rate_limit_retry_in_flight
            or self._rate_limit_retry_epoch != epoch
            or time.time() < self._blocked_until
        ):
            return False
        self._rate_limit_retry_epoch += 1
        self._rate_limit_retry_in_flight = True
        return True

    def _r2_cookies(self) -> aiohttp.CookieJar:
        """Lazily create the R2 cookie jar (requires a running loop)."""
        if self.__r2_cookies is None:
            self.__r2_cookies = aiohttp.CookieJar()
        return self.__r2_cookies

    def connect(self) -> bool:
        """Login to ariston cloud and get token"""

        try:
            response = self._post(
                f"{self.__api_url}{ARISTON_LOGIN}",
                {"usr": self.__username, "pwd": self.__password},
            )

            if response is None:
                return False

            self.__token = response["token"]

            return True

        except Exception as error:
            if isinstance(error, ConnectionException) and error.args[:1] == (429,):
                raise
            raise ConnectionException() from error

    def get_detailed_devices(self) -> list[Any]:
        """Get detailed cloud devices"""
        devices = self._get(f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}")
        if devices is not None:
            return list(devices)
        return []

    def get_detailed_velis_devices(self) -> list[Any]:
        """Get detailed cloud devices"""
        devices = self._get(f"{self.__api_url}{ARISTON_VELIS}/{ARISTON_PLANTS}")
        if devices is not None:
            return list(devices)
        return []

    def get_devices(self) -> list[Any]:
        """Get cloud devices"""
        devices = self._get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{ARISTON_LITE}"
        )
        if devices is not None:
            return list(devices)
        return []

    def get_features_for_device(self, gw_id: str) -> dict[str, Any]:
        """Get features for the device"""
        features = self._get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{gw_id}/features"
        )
        if features is not None:
            return features
        return {}

    def get_energy_account(self, gw_id: str) -> dict[str, Any]:
        """Get energy account for the device"""
        energy_account = self._get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_REPORTS}/{gw_id}/energyAccount"
        )
        if energy_account is not None:
            return energy_account
        return {}

    def get_consumptions_sequences(self, gw_id: str, usages: str) -> list[Any]:
        """Get consumption sequences for the device"""
        consumptions_sequences = self._get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_REPORTS}/{gw_id}/consSequencesApi8?usages={usages}"
        )
        if consumptions_sequences is not None:
            return list(consumptions_sequences)
        return []

    def get_consumptions_settings(self, gw_id: str) -> dict[str, Any]:
        """Get consumption settings"""
        consumptions_settings = self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{gw_id}/getConsumptionsSettings",
            {},
        )
        if consumptions_settings is not None:
            return consumptions_settings
        return {}

    def set_consumptions_settings(
        self,
        gw_id: str,
        consumptions_settings: dict[str, Any],
    ) -> None:
        """Get consumption settings"""
        self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{gw_id}/consumptionsSettings",
            consumptions_settings,
        )

    @staticmethod
    def get_items(features: dict[str, Any]) -> list[dict[str, int]]:
        """Get device properties and thermostat properties for visible zones."""
        items: list[dict[str, Any]] = DeviceProperties.list(0)
        for zone in features[DeviceFeatures.ZONES]:
            if not zone.get(ZoneAttribute.IS_HIDDEN, False):
                items.extend(ThermostatProperties.list(zone[ZoneAttribute.NUM]))
        return items

    def get_properties(
        self, gw_id: str, features: dict[str, Any], culture: str, umsys: str
    ) -> dict[str, Any]:
        """Get device properties"""
        properties = self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_DATA_ITEMS}/{gw_id}/get?umsys={umsys}",
            {
                "useCache": False,
                "items": self.get_items(features),
                "features": features,
                "culture": culture,
            },
        )
        if properties is not None:
            return properties
        return {}

    def get_bsb_plant_data(self, gw_id: str) -> dict[str, Any]:
        """Get BSB plant data."""
        data = self._get(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.Bsb.value}/{gw_id}"
        )
        if data is not None:
            return data
        return {}

    def get_velis_plant_data(self, plant_data: PlantData, gw_id: str) -> dict[str, Any]:
        """Get Velis properties"""
        data = self._get(f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}")
        if data is not None:
            return data
        return {}

    def get_velis_plant_settings(
        self, plant_data: PlantData, gw_id: str
    ) -> dict[str, Any]:
        """Get Velis settings"""
        settings = self._get(
            f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}/plantSettings"
        )
        if settings is not None:
            return settings
        return {}

    @staticmethod
    def _build_hybrid_menu_query(
        core_items: list[Any], discovered_ids: list[int]
    ) -> str:
        """Build a deduplicated comma-separated query preserving core menu items."""
        core_ids = [
            int(item_id) for item_id in MenuItemNames.core_values().split(",")
        ]
        ordered = list(
            dict.fromkeys(
                [*core_ids, *_collect_menu_item_ids(core_items), *discovered_ids]
            )
        )
        return ",".join(str(item_id) for item_id in ordered)

    def _get_cached_menu_queries(
        self, gw_id: str, include_hybrid_items: bool
    ) -> Optional[tuple[str, ...]]:
        """Return unexpired cached menu-item queries for a gateway, if any.

        An expired cache is kept and its deadline renewed before discovery
        runs. Successful discovery replaces it. If discovery fails, the next
        polls keep using it until the new deadline.
        """
        if not include_hybrid_items:
            return None
        expires_at = self._hybrid_menu_items_expires_at.get(gw_id)
        if expires_at is not None and time.time() >= expires_at:
            self._hybrid_menu_items_expires_at[gw_id] = (
                time.time() + _INCOMPLETE_MENU_CACHE_TTL_SECONDS
            )
            return None
        return self._hybrid_menu_items.get(gw_id)

    def _handle_cached_menu_error(
        self, gw_id: str, error: ConnectionException
    ) -> None:
        """Invalidate cached menu queries on 500/550 and lock grouped mode if needed."""
        status = error.args[0] if error.args else None
        if status not in (500, 550):
            raise error
        cached = self._hybrid_menu_items.pop(gw_id, None)
        self._hybrid_menu_items_expires_at.pop(gw_id, None)
        if cached is not None and len(cached) == 1:
            self._hybrid_menu_grouped_mode.add(gw_id)

    def _handle_cached_menu_failure(
        self, gw_id: str, error: ConnectionException
    ) -> NoReturn:
        """Update the menu cache after a failed cached query, then re-raise.

        The device keeps its last menu values on HTTP 500/550, so the poll sends
        no more menu requests. A failed combined query starts grouped mode and
        discovery runs on the next poll. In grouped mode the cache is kept, and
        discovery runs when it expires.
        """
        if gw_id not in self._hybrid_menu_grouped_mode:
            self._handle_cached_menu_error(gw_id, error)
        else:
            if error.args[:1] not in ((500,), (550,)):
                raise error
            self._hybrid_menu_items_expires_at.setdefault(
                gw_id, time.time() + _INCOMPLETE_MENU_CACHE_TTL_SECONDS
            )
        raise error

    def _store_discovered_menu_items(
        self,
        gw_id: str,
        core_items: list[Any],
        discovered_ids: list[int],
        working_queries: list[str],
        incomplete: bool,
    ) -> None:
        """Persist menu queries and set TTL when any item had a transient 500."""
        if gw_id in self._hybrid_menu_grouped_mode:
            self._hybrid_menu_items[gw_id] = tuple(dict.fromkeys(working_queries))
        else:
            self._hybrid_menu_items[gw_id] = (
                self._build_hybrid_menu_query(core_items, discovered_ids),
            )
        if incomplete:
            self._hybrid_menu_items_expires_at[gw_id] = (
                time.time() + _INCOMPLETE_MENU_CACHE_TTL_SECONDS
            )
        else:
            self._hybrid_menu_items_expires_at.pop(gw_id, None)

    def get_menu_items(
        self, gw_id: str, include_hybrid_items: bool = False
    ) -> list[dict[str, Any]]:
        """Get core menu items and, when requested, optional hybrid values."""
        cached_queries = self._get_cached_menu_queries(gw_id, include_hybrid_items)
        if cached_queries is not None:
            try:
                cached_items: list[dict[str, Any]] = []
                for query in cached_queries:
                    part = self._get(_menu_items_path(self.__api_url, gw_id, query))
                    if part:
                        cached_items.extend(part)
            except ConnectionException as error:
                self._handle_cached_menu_failure(gw_id, error)
            return cached_items

        core_query = MenuItemNames.core_values()
        items = self._get(_menu_items_path(self.__api_url, gw_id, core_query))
        if items is None or not include_hybrid_items:
            return items or []

        core_snapshot = list(items)
        discovered_ids: list[int] = []
        working_queries: list[str] = [core_query]
        incomplete = False
        for group in MenuItemNames.hybrid_groups():
            group_query = ",".join(str(item.value) for item in group)
            try:
                additional_items = self._get(
                    _menu_items_path(self.__api_url, gw_id, group_query)
                )
                group_ids = _collect_menu_item_ids(additional_items or [], group)
                group_queries = [group_query] if additional_items else []
            except ConnectionException as error:
                _raise_unless_http_500(error)
                additional_items, group_ids, group_queries = [], [], []
                for menu_item in group:
                    item_path = _menu_items_path(
                        self.__api_url, gw_id, str(menu_item.value)
                    )
                    try:
                        item_response = self._get(item_path)
                    except ConnectionException as item_error:
                        _raise_unless_http_500(item_error)
                        incomplete = True
                        _LOGGER.debug(
                            "Skipping unsupported GALEVO menu item %s",
                            menu_item.value,
                        )
                        continue
                    _record_menu_item_response(
                        additional_items, group_ids, group_queries, menu_item, item_response
                    )
            _record_menu_group_result(
                items, discovered_ids, working_queries, additional_items, group_ids, group_queries
            )

        self._store_discovered_menu_items(
            gw_id, core_snapshot, discovered_ids, working_queries, incomplete
        )
        return items

    def set_property(
        self,
        gw_id: str,
        zone_id: int,
        features: dict[str, Any],
        device_property: str,
        value: float,
        prev_value: float,
        umsys: str,
    ) -> None:
        """Set device properties"""
        self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_DATA_ITEMS}/{gw_id}/set?umsys={umsys}",
            {
                "items": [
                    {
                        "id": device_property,
                        "prevValue": prev_value,
                        "value": value,
                        "zone": zone_id,
                    }
                ],
                "features": features,
            },
        )

    def set_evo_number_of_showers(self, gw_id: str, number_of_showers: int) -> None:
        """Set Velis Evo number of showers"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.PD.value}/{gw_id}/showers",
            {
                "new": int(number_of_showers),
            },
        )

    def set_evo_mode(self, gw_id: str, value: WaterHeaterMode) -> None:
        """Set Velis Evo mode"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/mode",
            {
                "new": value.value,
            },
        )

    def set_lydos_mode(self, gw_id: str, value: LydosPlantMode) -> None:
        """Set Velis Lydos mode"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Se.value}/{gw_id}/mode",
            {
                "new": value.value,
            },
        )

    def set_nuos_mode(self, gw_id: str, value: NuosSplitOperativeMode) -> None:
        """Set Velis Nuos mode"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/operativeMode",
            {
                "new": value.value,
            },
        )

    def set_bsb_mode(self, gw_id: str, value: BsbOperativeMode) -> None:
        """Set Bsb mode"""
        self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.Bsb.value}/{gw_id}/dhwMode",
            {
                "new": value.value,
            },
        )

    def set_bsb_zone_mode(
        self,
        gw_id: str,
        zone: int,
        value: BsbZoneMode,
        old_value: BsbZoneMode,
        is_cooling: bool,
    ) -> None:
        """Set Bsb zone mode"""
        self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_BSB_ZONES}/{gw_id}/{zone}/mode?isCooling={is_cooling}",
            {"new": value.value, "old": old_value.value},
        )

    def set_evo_temperature(self, gw_id: str, value: float) -> None:
        """Set Velis Evo temperature"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/temperature",
            {
                "new": value,
            },
        )

    def set_lydos_temperature(self, gw_id: str, value: float) -> None:
        """Set Velis Lydos temperature"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Se.value}/{gw_id}/temperature",
            {
                "new": value,
            },
        )

    def set_nuos_temperature(
        self,
        gw_id: str,
        comfort: float,
        reduced: float,
        old_comfort: Optional[float],
        old_reduced: Optional[float],
    ) -> None:
        """Set Nuos temperature"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/temperatures",
            {
                "new": {
                    "comfort": comfort,
                    "reduced": reduced,
                },
                "old": {
                    "comfort": old_comfort,
                    "reduced": old_reduced,
                },
            },
        )

    def set_bsb_temperature(
        self,
        gw_id: str,
        comfort: float,
        reduced: float,
        old_comfort: Optional[float],
        old_reduced: Optional[float],
    ) -> None:
        """Set Bsb temperature"""
        self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.Bsb.value}/{gw_id}/dhwTemp",
            {
                "new": {
                    "comf": comfort,
                    "econ": reduced,
                },
                "old": {
                    "comf": old_comfort,
                    "econ": old_reduced,
                },
            },
        )

    def set_bsb_zone_temperature(
        self,
        gw_id: str,
        zone: int,
        comfort: float,
        reduced: float,
        old_comfort: Optional[float],
        old_reduced: Optional[float],
        is_cooling: bool,
    ) -> None:
        """Set Bsb zone temperature"""
        self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_BSB_ZONES}/{gw_id}/{zone}/temperatures?isCooling={is_cooling}",
            {
                "new": {
                    "comf": comfort,
                    "econ": reduced,
                },
                "old": {
                    "comf": old_comfort,
                    "econ": old_reduced,
                },
            },
        )

    def set_nous_boost(self, gw_id: str, boost: bool) -> None:
        """ "Set Nous boost"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/boost",
            boost,
        )

    def set_evo_eco_mode(self, gw_id: str, eco_mode: bool) -> None:
        """Set Velis Evo eco mode"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/switchEco",
            eco_mode,
        )

    def set_lux_power_option(self, gw_id: str, power_option: bool) -> None:
        """Set Velis Lux2 power option"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/switchPowerOption",
            power_option,
        )

    def set_velis_power(self, plant_data: PlantData, gw_id: str, power: bool) -> None:
        """Set Velis power"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}/switch",
            power,
        )

    def set_velis_plant_setting(
        self,
        plant_data: PlantData,
        gw_id: str,
        setting: str,
        value: float,
        old_value: float,
    ) -> None:
        """Set Velis plant setting"""
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}/plantSettings",
            {setting: {"new": value, "old": old_value}},
        )

    def get_thermostat_time_progs(
        self, gw_id: str, zone: int, umsys: str
    ) -> dict[str, Any]:
        """Get thermostat time programs"""
        thermostat_time_progs = self._get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_TIME_PROGS}/{gw_id}/ChZn{zone}?umsys={umsys}",
        )
        if thermostat_time_progs is not None:
            return thermostat_time_progs
        return {}

    def set_holiday(
        self,
        gw_id: str,
        holiday_end_date: Optional[str],
    ) -> None:
        """Set holidays"""
        self._post(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.PD}/{gw_id}/holiday",
            {
                "new": holiday_end_date,
            },
        )

    def set_velis_slp_holiday(
        self,
        gw_id: str,
        holiday_end_date: Optional[str],
    ) -> None:
        """Set holiday on a Velis Slp (Nuos) device.

        Pass an ISO-formatted end date string to schedule the holiday, or
        ``None`` to clear it.
        """
        self._post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/holiday",
            {
                "new": holiday_end_date,
            },
        )

    def get_bus_errors(self, gw_id: str) -> list[Any]:
        """Get bus errors"""
        bus_errors = self._get(
            f"{self.__api_url}{ARISTON_BUS_ERRORS}?gatewayId={gw_id}&blockingOnly=False&culture=en-US"
        )
        if bus_errors is not None:
            return list(bus_errors)
        return []

    def __request(
        self,
        method: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
        body: Any = None,
        is_retry: bool = False,
        rate_limit_retry: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Request with requests"""
        if not rate_limit_retry and time.time() < self._blocked_until:
            raise self._rate_limit_exception(
                "Rate limited; skipping request until the block window ends"
            )
        headers: dict[str, Any] = {
            "User-Agent": self.__user_agent,
            "ar.authToken": self.__token,
        }

        _log_request(method, path, params)
        response = requests.request(
            method, path, params=params, json=body, headers=headers, timeout=30
        )
        if not response.ok:
            match response.status_code:
                case 405:
                    if not is_retry:
                        if self.connect():
                            return self.__request(method, path, params, body, True)
                        raise ConnectionException("Login failed (password changed?)")
                    raise ConnectionException("Invalid token")
                case 404:
                    return None
                case 429:
                    return self.__handle_rate_limit(
                        response, is_retry, method, path, params, body
                    )
                case _:
                    if not is_retry:
                        time.sleep(5)
                        return self.__request(method, path, params, body, True)
                    raise ConnectionException(response.status_code)

        if time.time() >= self._blocked_until:
            self._rate_limit_streak = 0
        if len(response.content) > 0:
            json = response.json()
            _log_response_json(json)
            return json

        return None

    def _post(self, path: str, body: Any) -> Any:
        """POST request"""
        return self.__request("POST", path, None, body)

    def __handle_rate_limit(
        self,
        response,
        is_retry: bool,
        method: str,
        path: str,
        params: Optional[dict[str, Any]],
        body: Any,
    ) -> Optional[dict[str, Any]]:
        """Sleep out the 429 block window, retry once, per-instance deadline."""
        content = response.content
        headers = getattr(response, "headers", None)
        retry_plan = self._prepare_rate_limit_retry(content, headers, is_retry)
        if retry_plan is not None:
            wait_seconds, epoch = retry_plan
            time.sleep(wait_seconds)
            if self._claim_rate_limit_retry(epoch):
                try:
                    return self.__request(method, path, params, body, True, True)
                finally:
                    self._rate_limit_retry_in_flight = False
        raise self._rate_limit_exception(content.decode())

    def _get(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        """GET request"""
        return self.__request("GET", path, params, None)

    def _check_r2_metering_allowed(self) -> None:
        """Raise before an R2 metering request that must not be sent.

        The web app has a fixed address, so with another API URL the
        configured credentials would go to Ariston NET instead of the API
        the caller chose. A 429 from the web app pauses metering until its
        cooldown ends, and so does a block on the REST API.
        """
        if _origin(self.__api_url) != _origin(ARISTON_R2_BASE_URL):
            raise ConnectionException(
                "R2 metering is only available with the Ariston NET API URL"
            )
        now = time.time()
        if now < self._r2_blocked_until:
            raise ConnectionException(
                429,
                "R2 rate limited; skipping request until the cooldown ends",
                retry_after=self._r2_blocked_until - now,
            )
        if now < self._blocked_until:
            raise self._rate_limit_exception(
                "Rate limited; skipping request until the block window ends"
            )

    def _r2_rate_limit_exception(
        self, content: bytes, headers: Any
    ) -> ConnectionException:
        """Start the R2 cooldown after a 429 and return the error to raise.

        The body and the Retry-After header can each state a wait; the
        longest one counts. Without either, the wait doubles with each further
        429 until a metering read is answered. 429s to requests that were
        already in flight during a cooldown count only once.
        """
        now = time.time()
        stated = [
            delay
            for delay in (
                _parse_block_delay(content),
                _parse_retry_after_delay(headers, now),
            )
            if delay is not None
        ]
        if stated:
            delay = max(1.0, *stated)
        else:
            if now >= self._r2_blocked_until:
                self._r2_rate_limit_streak += 1
            delay = _unparsable_cooldown_seconds(max(1, self._r2_rate_limit_streak))
        self._r2_blocked_until = max(self._r2_blocked_until, now + delay)
        remaining = self._r2_blocked_until - now
        _LOGGER.warning(
            "R2 web app rate limited (429); pausing R2 metering for %s seconds",
            math.ceil(remaining),
        )
        return ConnectionException(
            429, "R2 web app rate limited (HTTP 429)", retry_after=remaining
        )

    def _r2_session(self) -> requests.Session:
        """Lazily create the R2 requests session (holds the auth cookies)."""
        if self.__r2_requests_session is None:
            self.__r2_requests_session = requests.Session()
            self.__r2_requests_session.headers["User-Agent"] = ARISTON_R2_USER_AGENT
        return self.__r2_requests_session

    def _r2_login(self, *, metering: bool = False) -> None:
        """Log in to the R2 web app (form + anti-forgery token, cookie session).

        For metering, each of the two requests first checks that it may go
        out, and an HTTP 429 starts the web app cooldown. The Nuos setters
        keep the plain HTTP errors.
        """
        self.__r2_logged_in = False
        if metering:
            self._check_r2_metering_allowed()
        session = self._r2_session()
        login_page = session.get(ARISTON_R2_LOGIN_PAGE)
        if metering and login_page.status_code == 429:
            raise self._r2_rate_limit_exception(login_page.content, login_page.headers)
        if login_page.status_code != 200:
            raise ConnectionException(
                f"R2 login page returned HTTP {login_page.status_code}"
            )
        match = re.search(
            r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', login_page.text
        )
        if match is None:
            raise ConnectionException(
                "R2 login page has no __RequestVerificationToken"
            )
        if metering:
            self._check_r2_metering_allowed()
        login = session.post(
            ARISTON_R2_LOGIN_PAGE,
            data={
                "__RequestVerificationToken": match.group(1),
                "email": self.__username,
                "password": self.__password,
                "rememberMe": "false",
            },
            allow_redirects=False,
        )
        if metering and login.status_code == 429:
            raise self._r2_rate_limit_exception(login.content, login.headers)
        if login.status_code not in (200, 302):
            raise ConnectionException(f"R2 login returned HTTP {login.status_code}")
        self.__r2_logged_in = True

    def _r2_get_slp_plant_data(self, gw_id: str) -> dict[str, Any]:
        """Read the Nuos Split plant data through the R2 web app."""
        response = self._r2_session().get(ARISTON_R2_SLP_GET_DATA.format(gw_id))
        if response.status_code != 200:
            raise ConnectionException(
                f"R2 GetData returned HTTP {response.status_code}"
            )
        try:
            body = response.json()
            return body["data"]["plantData"]
        except (KeyError, ValueError) as err:
            # An expired R2 forms-auth session redirects to the login page:
            # HTTP 200 text/html. Surface as ConnectionException so the
            # caller's fresh-login retry fires.
            raise ConnectionException(_R2_GETDATA_NO_PLANT_DATA) from err

    def _r2_post_set_data(self, gw_id: str, payload: dict[str, Any]) -> None:
        """POST the R2 SetData envelope and validate the response."""
        response = self._r2_session().post(
            ARISTON_R2_SLP_SET_DATA.format(gw_id),
            json=payload,
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        if response.status_code != 200:
            raise ConnectionException(
                f"R2 SetData returned HTTP {response.status_code}"
            )
        try:
            body = response.json()
        except ValueError as err:
            raise ConnectionException(_R2_SETDATA_NON_JSON) from err
        if isinstance(body, dict) and body.get("success") is False:
            raise ConnectionException(
                f"R2 SetData reported failure: {_redact_log_data(body)}"
            )

    def set_nuos_mode_via_r2(self, gw_id: str, value: NuosSplitOperativeMode) -> None:
        """Set a Nuos Split operative mode through the R2 web app.

        api/v2 operativeMode accepts values 1+ but silently drops 0 (GREEN);
        this endpoint applies every value — it is what the official app uses.
        """
        if not self.__r2_logged_in:
            self._r2_login()
        try:
            plant_data = self._r2_get_slp_plant_data(gw_id)
        except ConnectionException:
            # Session may have expired; one fresh login, then retry the read.
            self._r2_login()
            plant_data = self._r2_get_slp_plant_data(gw_id)
        self._r2_post_set_data(
            gw_id, self._build_nuos_r2_payload(plant_data, value.value)
        )

    def set_nuos_plant_mode_via_r2(
        self, gw_id: str, value: NuosSplitPlantMode
    ) -> None:
        """Set the Nuos Split plant mode (Manual / Program) via the R2 web app.

        The official app writes it as ``viewModel.plantMode`` in the same
        PlantHomeSlp/SetData envelope used for the operative mode; the cloud
        then reports it back as ``mode`` in slpPlantData.
        """
        if not self.__r2_logged_in:
            self._r2_login()
        try:
            plant_data = self._r2_get_slp_plant_data(gw_id)
        except ConnectionException:
            self._r2_login()
            plant_data = self._r2_get_slp_plant_data(gw_id)
        self._r2_post_set_data(
            gw_id, self._build_nuos_r2_payload(plant_data, plant_mode=value.value)
        )

    def get_metering_data(
        self, gw_id: str, features: dict[str, Any], has_cooling: Optional[bool]
    ) -> dict[str, Any]:
        """Get the web app's metering data (energy used and produced).

        Each request also checks first that it may go out: another call can
        start a cooldown while this one waits for an answer.
        """
        self._check_r2_metering_allowed()
        body = {"features": features, "hasCooling": has_cooling}
        if not self.__r2_logged_in:
            self._r2_login(metering=True)
        try:
            return self._r2_get_metering_data(gw_id, body)
        except ConnectionException as error:
            if error.args[:1] == (429,):
                raise
            # Session may have expired; one fresh login, then retry the read.
            self._r2_login(metering=True)
            return self._r2_get_metering_data(gw_id, body)

    def _r2_get_metering_data(
        self, gw_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """POST the R2 metering request and return its data."""
        self._check_r2_metering_allowed()
        # An expired session answers with a redirect to the login page. Following
        # it would send a request without the check, so the retry logs in instead.
        response = self._r2_session().post(
            ARISTON_R2_METERING_GET_DATA.format(gw_id),
            json=body,
            headers={"X-Requested-With": "XMLHttpRequest"},
            timeout=30,
            allow_redirects=False,
        )
        if response.status_code == 429:
            raise self._r2_rate_limit_exception(response.content, response.headers)
        if response.status_code != 200:
            raise ConnectionException(response.status_code)
        if time.time() >= self._r2_blocked_until:
            self._r2_rate_limit_streak = 0
        try:
            payload = response.json()
        except ValueError as err:
            raise ConnectionException(_R2_METERING_NON_JSON) from err
        return self._r2_metering_data(payload)

    @staticmethod
    def _r2_metering_data(payload: Any) -> dict[str, Any]:
        """Return the data of a successful R2 metering answer."""
        if (
            not isinstance(payload, dict)
            or payload.get("ok") is not True
            or not isinstance(payload.get("data"), dict)
        ):
            raise ConnectionException("R2 metering returned no data")
        return payload["data"]

    async def async_connect(self) -> bool:
        """Async login to ariston cloud and get token"""

        try:
            response = await self._async_post(
                f"{self.__api_url}{ARISTON_LOGIN}",
                {"usr": self.__username, "pwd": self.__password},
            )

            if response is None:
                return False

            self.__token = response["token"]

            return True

        except Exception as error:
            if isinstance(error, ConnectionException) and error.args[:1] == (429,):
                raise
            raise ConnectionException() from error

    async def async_get_detailed_devices(self) -> list[Any]:
        """Async get detailed cloud devices"""
        detailed_devices = await self._async_get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}"
        )
        if detailed_devices is not None:
            return list(detailed_devices)
        return []

    async def async_get_detailed_velis_devices(self) -> list[Any]:
        """Async get detailed cloud devices"""
        detailed_velis_devices = await self._async_get(
            f"{self.__api_url}{ARISTON_VELIS}/{ARISTON_PLANTS}"
        )
        if detailed_velis_devices is not None:
            return list(detailed_velis_devices)
        return []

    async def async_get_devices(self) -> list[Any]:
        """Async get cloud devices"""
        devices = await self._async_get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{ARISTON_LITE}"
        )
        if devices is not None:
            return list(devices)
        return []

    async def async_get_features_for_device(
        self, gw_id: str
    ) -> Optional[dict[str, Any]]:
        """Async get features for the device"""
        return await self._async_get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{gw_id}/features"
        )

    async def async_get_energy_account(self, gw_id: str) -> dict[str, Any]:
        """Async get energy account for the device"""
        energy_account = await self._async_get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_REPORTS}/{gw_id}/energyAccount"
        )
        if energy_account is not None:
            return energy_account
        return {}

    async def async_get_consumptions_sequences(
        self, gw_id: str, usages: str
    ) -> list[Any]:
        """Async get consumption sequences for the device"""
        consumptions_sequences = await self._async_get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_REPORTS}/{gw_id}/consSequencesApi8?usages={usages}"
        )
        if consumptions_sequences is not None:
            return list(consumptions_sequences)
        return []

    async def async_get_consumptions_settings(self, gw_id: str) -> dict[str, Any]:
        """Async get consumption settings"""
        consumptions_settings = await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{gw_id}/getConsumptionsSettings",
            {},
        )
        if consumptions_settings is not None:
            return consumptions_settings
        return {}

    async def async_set_consumptions_settings(
        self,
        gw_id: str,
        consumptions_settings: dict[str, Any],
    ) -> None:
        """Async set consumption settings"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_PLANTS}/{gw_id}/consumptionsSettings",
            consumptions_settings,
        )

    async def async_get_properties(
        self, gw_id: str, features: dict[str, Any], culture: str, umsys: str
    ) -> dict[str, Any]:
        """Async get device properties"""
        path = f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_DATA_ITEMS}/{gw_id}/get?umsys={umsys}"
        items = self.get_items(features)
        try:
            properties = await self._async_request_properties(
                path, items, features, culture, False, retry_on_http_500=False
            )
        except (ConnectionException, asyncio.TimeoutError) as error:
            if (
                isinstance(error, ConnectionException)
                and error.args[:1] != (500,)
            ) or not items:
                raise
            _LOGGER.warning(
                "GALEVO properties batch of %s items failed (%s); trying smaller requests or cache",
                len(items),
                "HTTP 500" if isinstance(error, ConnectionException) else "timeout",
            )
            properties = await self._async_recover_properties(
                path, items, features, culture, error
            )
        if properties is not None:
            return properties
        return {}

    async def _async_request_properties(
        self,
        path: str,
        items: list[dict[str, Any]],
        features: dict[str, Any],
        culture: str,
        use_cache: bool,
        *,
        retry_on_http_500: bool = True,
    ) -> Any:
        """Request a group of GALEVO properties."""
        return await self._async_post(
            path,
            {
                "useCache": use_cache,
                "items": items,
                "features": features,
                "culture": culture,
            },
            timeout_seconds=90,
            retry_on_http_500=retry_on_http_500,
            retry_on_http_429=False,
        )

    async def _async_cached_property(
        self,
        path: str,
        item: dict[str, Any],
        features: dict[str, Any],
        culture: str,
    ) -> Any:
        """Retry a property with the provider cache after a server error or timeout."""
        _LOGGER.warning(
            "GALEVO property %s failed or timed out; trying cached value",
            item["id"],
        )
        try:
            return await self._async_request_properties(
                path, [item], features, culture, True
            )
        except ConnectionException as error:
            _LOGGER.warning(
                "GALEVO property %s also failed with cache (HTTP %s)",
                item["id"],
                error.args[0] if error.args else "unknown",
            )
            raise

    async def _async_recover_property_chunk(
        self,
        path: str,
        chunk: list[dict[str, Any]],
        features: dict[str, Any],
        culture: str,
    ) -> list[dict[str, Any]]:
        """Split a failed chunk, or use the cache for a single property."""
        try:
            response = await self._async_request_properties(
                path, chunk, features, culture, False, retry_on_http_500=False
            )
        except (ConnectionException, asyncio.TimeoutError) as error:
            if isinstance(error, ConnectionException) and error.args[:1] != (500,):
                raise
            if len(chunk) == 1:
                response = await self._async_cached_property(
                    path, chunk[0], features, culture
                )
            else:
                middle = (len(chunk) + 1) // 2
                left = await self._async_recover_property_chunk(
                    path, chunk[:middle], features, culture
                )
                right = await self._async_recover_property_chunk(
                    path, chunk[middle:], features, culture
                )
                return left + right
        return response.get("items", []) if response else []

    async def _async_recover_properties(
        self,
        path: str,
        items: list[dict[str, Any]],
        features: dict[str, Any],
        culture: str,
        initial_error: ConnectionException | asyncio.TimeoutError,
    ) -> dict[str, Any]:
        """Collect smaller requests or a cached value after the full batch fails."""
        properties = {"features": features, "items": []}
        if len(items) == 1:
            response = await self._async_cached_property(
                path, items[0], features, culture
            )
            if response:
                properties["items"].extend(response.get("items", []))
        else:
            chunk_size = _PROPERTY_FALLBACK_CHUNK_SIZE
            if len(items) <= chunk_size:
                chunk_size = (len(items) + 1) // 2
            for index in range(0, len(items), chunk_size):
                properties["items"].extend(
                    await self._async_recover_property_chunk(
                        path, items[index : index + chunk_size], features, culture
                    )
                )
        if not properties["items"]:
            raise initial_error
        return properties

    async def async_get_bsb_plant_data(self, gw_id: str) -> dict[str, Any]:
        """Get BSB plant data."""
        data = await self._async_get(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.Bsb.value}/{gw_id}"
        )
        if data is not None:
            return data
        return {}

    async def async_get_velis_plant_data(
        self, plant_data: PlantData, gw_id: str
    ) -> dict[str, Any]:
        """Async get Velis properties"""
        med_plant_data = await self._async_get(
            f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}"
        )
        if med_plant_data is not None:
            return med_plant_data
        return {}

    async def async_get_velis_plant_settings(
        self, plant_data: PlantData, gw_id: str
    ) -> dict[str, Any]:
        """Async get Velis settings"""
        med_plant_settings = await self._async_get(
            f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}/plantSettings"
        )
        if med_plant_settings is not None:
            return med_plant_settings
        return {}

    async def async_get_menu_items(
        self, gw_id: str, include_hybrid_items: bool = False
    ) -> list[dict[str, Any]]:
        """Async get core menu items and optional hybrid values."""
        cached_queries = self._get_cached_menu_queries(gw_id, include_hybrid_items)
        if cached_queries is not None:
            try:
                cached_items: list[dict[str, Any]] = []
                for query in cached_queries:
                    part = await self._async_get(
                        _menu_items_path(self.__api_url, gw_id, query)
                    )
                    if part:
                        cached_items.extend(part)
            except ConnectionException as error:
                self._handle_cached_menu_failure(gw_id, error)
            return cached_items

        core_query = MenuItemNames.core_values()
        items = await self._async_get(_menu_items_path(self.__api_url, gw_id, core_query))
        if items is None or not include_hybrid_items:
            return items or []

        core_snapshot = list(items)
        discovered_ids: list[int] = []
        working_queries: list[str] = [core_query]
        incomplete = False
        for group in MenuItemNames.hybrid_groups():
            group_query = ",".join(str(item.value) for item in group)
            try:
                additional_items = await self._async_get(
                    _menu_items_path(self.__api_url, gw_id, group_query),
                    retry_on_http_500=False,
                )
                group_ids = _collect_menu_item_ids(additional_items or [], group)
                group_queries = [group_query] if additional_items else []
            except ConnectionException as error:
                _raise_unless_http_500(error)
                additional_items, group_ids, group_queries = [], [], []
                for menu_item in group:
                    item_path = _menu_items_path(
                        self.__api_url, gw_id, str(menu_item.value)
                    )
                    try:
                        item_response = await self._async_get(
                            item_path, retry_on_http_500=False
                        )
                    except ConnectionException as item_error:
                        _raise_unless_http_500(item_error)
                        incomplete = True
                        _LOGGER.debug(
                            "Skipping unsupported GALEVO menu item %s",
                            menu_item.value,
                        )
                        continue
                    _record_menu_item_response(
                        additional_items, group_ids, group_queries, menu_item, item_response
                    )
            _record_menu_group_result(
                items, discovered_ids, working_queries, additional_items, group_ids, group_queries
            )

        self._store_discovered_menu_items(
            gw_id, core_snapshot, discovered_ids, working_queries, incomplete
        )
        return items

    async def async_set_property(
        self,
        gw_id: str,
        zone_id: int,
        features: dict[str, Any],
        device_property: str,
        value: float,
        prev_value: float,
        umsys: str,
    ) -> None:
        """Async set device properties"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_DATA_ITEMS}/{gw_id}/set?umsys={umsys}",
            {
                "items": [
                    {
                        "id": device_property,
                        "prevValue": prev_value,
                        "value": value,
                        "zone": zone_id,
                    }
                ],
                "features": features,
            },
        )

    async def async_set_evo_number_of_showers(
        self, gw_id: str, number_of_showers: int
    ) -> None:
        """Set Velis Evo number of showers"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.PD.value}/{gw_id}/showers",
            {
                "new": int(number_of_showers),
            },
        )

    async def async_set_evo_mode(self, gw_id: str, value: WaterHeaterMode) -> None:
        """Async set Velis Evo mode"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/mode",
            {
                "new": value.value,
            },
        )

    async def async_set_lydos_mode(self, gw_id: str, value: LydosPlantMode) -> None:
        """Async set Velis Lydos mode"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Se.value}/{gw_id}/mode",
            {
                "new": value.value,
            },
        )

    async def async_set_nuos_mode(
        self, gw_id: str, value: NuosSplitOperativeMode
    ) -> None:
        """Async set Velis Nuos mode"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/operativeMode",
            {
                "new": value.value,
            },
        )

    @staticmethod
    def _build_nuos_r2_payload(
        plant_data: dict[str, Any],
        op_mode: Optional[int] = None,
        plant_mode: Optional[int] = None,
    ) -> dict[str, Any]:
        """Build the R2 PlantHomeSlp/SetData envelope.

        Mirrors the official web app: the cached plantData is echoed back
        and only the viewModel fields change. ``op_mode`` is the operative
        mode (GREEN, COMFORT...), ``plant_mode`` the Manual/Program switch
        (``NuosSplitPlantMode``). ``None`` keeps the current cloud value.
        """
        if op_mode is None:
            op_mode = plant_data.get("opMode")
        if plant_mode is None:
            plant_mode = plant_data.get("mode")
        return {
            "plantData": {
                "__type__": ["my.entities.entityiface", "my.entities.slpplantdata"],
                "gatewayId": plant_data.get("gw"),
                "on": plant_data.get("on"),
                "mode": plant_data.get("mode"),
                "waterTemp": plant_data.get("waterTemp"),
                "comfortTemp": plant_data.get("comfortTemp"),
                "reducedTemp": plant_data.get("reducedTemp"),
                "procReqTemp": plant_data.get("procReqTemp"),
                "opMode": plant_data.get("opMode"),
                "holidayUntil": plant_data.get("holidayUntil"),
                "boostOn": plant_data.get("boostOn"),
                "hpState": plant_data.get("hpState"),
            },
            "viewModel": {
                "on": plant_data.get("on"),
                "plantMode": plant_mode,
                "opMode": op_mode,
                "boostOn": plant_data.get("boostOn"),
                "comfortTemp": plant_data.get("comfortTemp"),
                "holidayUntil": plant_data.get("holidayUntil"),
            },
        }

    async def _async_r2_login(self, *, metering: bool = False) -> None:
        """Log in to the R2 web app (form + anti-forgery token, cookie session).

        For metering, each of the two requests first checks that it may go
        out, and an HTTP 429 starts the web app cooldown. The Nuos setters
        keep the plain HTTP errors.
        """
        self.__r2_logged_in = False
        if metering:
            self._check_r2_metering_allowed()
        async with aiohttp.ClientSession(
            cookie_jar=self._r2_cookies(),
            headers={"User-Agent": ARISTON_R2_USER_AGENT},
        ) as session:
            async with session.get(ARISTON_R2_LOGIN_PAGE) as response:
                if metering and response.status == 429:
                    raise self._r2_rate_limit_exception(
                        await _async_read_rate_limit_body(response), response.headers
                    )
                html = await response.text()
                if response.status != 200:
                    raise ConnectionException(
                        f"R2 login page returned HTTP {response.status}"
                    )
                match = re.search(
                    r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', html
                )
                if match is None:
                    raise ConnectionException(
                        "R2 login page has no __RequestVerificationToken"
                    )
                verification_token = match.group(1)

            if metering:
                self._check_r2_metering_allowed()
            async with session.post(
                ARISTON_R2_LOGIN_PAGE,
                data={
                    "__RequestVerificationToken": verification_token,
                    "email": self.__username,
                    "password": self.__password,
                    "rememberMe": "false",
                },
                allow_redirects=False,
            ) as response:
                if metering and response.status == 429:
                    raise self._r2_rate_limit_exception(
                        await _async_read_rate_limit_body(response), response.headers
                    )
                if response.status not in (200, 302):
                    raise ConnectionException(
                        f"R2 login returned HTTP {response.status}"
                    )
        self.__r2_logged_in = True

    async def _async_r2_get_slp_plant_data(self, gw_id: str) -> dict[str, Any]:
        """Read the Nuos Split plant data through the R2 web app."""
        async with aiohttp.ClientSession(
            cookie_jar=self._r2_cookies(),
            headers={"User-Agent": ARISTON_R2_USER_AGENT},
        ) as session:
            async with session.get(
                ARISTON_R2_SLP_GET_DATA.format(gw_id)
            ) as response:
                if response.status != 200:
                    raise ConnectionException(
                        f"R2 GetData returned HTTP {response.status}"
                    )
                try:
                    body = await _async_read_response_json(
                        response, _R2_GETDATA_NO_PLANT_DATA
                    )
                    return body["data"]["plantData"]
                except (KeyError, ValueError) as err:
                    # An expired R2 forms-auth session redirects to the login
                    # page: HTTP 200 text/html. Surface as ConnectionException
                    # so the caller's fresh-login retry fires.
                    raise ConnectionException(_R2_GETDATA_NO_PLANT_DATA) from err

    async def async_set_nuos_mode_via_r2(
        self, gw_id: str, value: NuosSplitOperativeMode
    ) -> None:
        """Set a Nuos Split operative mode through the R2 web app.

        api/v2 operativeMode accepts values 1+ but silently drops 0 (GREEN);
        this endpoint applies every value — it is what the official app uses.
        """
        if not self.__r2_logged_in:
            await self._async_r2_login()
        try:
            plant_data = await self._async_r2_get_slp_plant_data(gw_id)
        except ConnectionException:
            # Session may have expired; one fresh login, then retry the read.
            await self._async_r2_login()
            plant_data = await self._async_r2_get_slp_plant_data(gw_id)
        payload = self._build_nuos_r2_payload(plant_data, value.value)
        await self._async_r2_post_set_data(gw_id, payload)

    async def async_set_nuos_plant_mode_via_r2(
        self, gw_id: str, value: NuosSplitPlantMode
    ) -> None:
        """Async set the Nuos Split plant mode (Manual / Program) via R2."""
        if not self.__r2_logged_in:
            await self._async_r2_login()
        try:
            plant_data = await self._async_r2_get_slp_plant_data(gw_id)
        except ConnectionException:
            await self._async_r2_login()
            plant_data = await self._async_r2_get_slp_plant_data(gw_id)
        payload = self._build_nuos_r2_payload(plant_data, plant_mode=value.value)
        await self._async_r2_post_set_data(gw_id, payload)

    async def _async_r2_post_set_data(
        self, gw_id: str, payload: dict[str, Any]
    ) -> None:
        """POST the R2 SetData envelope and validate the response."""
        async with aiohttp.ClientSession(
            cookie_jar=self._r2_cookies(),
            headers={
                "User-Agent": ARISTON_R2_USER_AGENT,
                "X-Requested-With": "XMLHttpRequest",
            },
        ) as session:
            async with session.post(
                ARISTON_R2_SLP_SET_DATA.format(gw_id), json=payload
            ) as response:
                if response.status != 200:
                    raise ConnectionException(
                        f"R2 SetData returned HTTP {response.status}"
                    )
                try:
                    body = await _async_read_response_json(
                        response, _R2_SETDATA_NON_JSON
                    )
                except ValueError as err:
                    # An expired session turns the POST into a redirect to
                    # the login page (HTTP 200 text/html) — auth failure,
                    # not success.
                    raise ConnectionException(_R2_SETDATA_NON_JSON) from err
        if isinstance(body, dict) and body.get("success") is False:
            raise ConnectionException(
                f"R2 SetData reported failure: {_redact_log_data(body)}"
            )

    async def async_get_metering_data(
        self, gw_id: str, features: dict[str, Any], has_cooling: Optional[bool]
    ) -> dict[str, Any]:
        """Async get the web app's metering data (energy used and produced).

        Each request also checks first that it may go out: another call can
        start a cooldown while this one waits for an answer.
        """
        self._check_r2_metering_allowed()
        body = {"features": features, "hasCooling": has_cooling}
        if not self.__r2_logged_in:
            await self._async_r2_login(metering=True)
        try:
            return await self._async_r2_get_metering_data(gw_id, body)
        except ConnectionException as error:
            if error.args[:1] == (429,):
                raise
            # Session may have expired; one fresh login, then retry the read.
            await self._async_r2_login(metering=True)
            return await self._async_r2_get_metering_data(gw_id, body)

    async def _async_r2_get_metering_data(
        self, gw_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Async POST the R2 metering request and return its data."""
        self._check_r2_metering_allowed()
        async with aiohttp.ClientSession(
            cookie_jar=self._r2_cookies(),
            headers={
                "User-Agent": ARISTON_R2_USER_AGENT,
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=aiohttp.ClientTimeout(total=30),
        ) as session:
            # An expired session answers with a redirect to the login page.
            # Following it would send a request without the check, so the
            # retry logs in instead.
            async with session.post(
                ARISTON_R2_METERING_GET_DATA.format(gw_id),
                json=body,
                allow_redirects=False,
            ) as response:
                if response.status == 429:
                    raise self._r2_rate_limit_exception(
                        await _async_read_rate_limit_body(response), response.headers
                    )
                if response.status != 200:
                    raise ConnectionException(response.status)
                if time.time() >= self._r2_blocked_until:
                    self._r2_rate_limit_streak = 0
                try:
                    payload = await _async_read_response_json(
                        response, _R2_METERING_NON_JSON
                    )
                except ValueError as err:
                    raise ConnectionException(_R2_METERING_NON_JSON) from err
        return self._r2_metering_data(payload)

    async def async_set_bsb_mode(self, gw_id: str, value: BsbOperativeMode) -> None:
        """Async set Bsb mode"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.Bsb.value}/{gw_id}/dhwMode",
            {
                "new": value.value,
            },
        )

    async def async_set_bsb_zone_mode(
        self,
        gw_id: str,
        zone: int,
        value: BsbZoneMode,
        old_value: BsbZoneMode,
        is_cooling: bool,
    ) -> None:
        """Async set Bsb zone mode"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_BSB_ZONES}/{gw_id}/{zone}/mode?isCooling={is_cooling}",
            {"new": value.value, "old": old_value.value},
        )

    async def async_set_evo_temperature(self, gw_id: str, value: float) -> None:
        """Async set Velis Evo temperature"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/temperature",
            {
                "new": value,
            },
        )

    async def async_set_lydos_temperature(self, gw_id: str, value: float) -> None:
        """Async set Velis Lydos temperature"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Se.value}/{gw_id}/temperature",
            {
                "new": value,
            },
        )

    async def async_set_nuos_temperature(
        self,
        gw_id: str,
        comfort: float,
        reduced: float,
        old_comfort: Optional[float],
        old_reduced: Optional[float],
    ) -> None:
        """Async set Velis Lydos temperature"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/temperatures",
            {
                "new": {
                    "comfort": comfort,
                    "reduced": reduced,
                },
                "old": {
                    "comfort": old_comfort,
                    "reduced": old_reduced,
                },
            },
        )

    async def async_set_bsb_temperature(
        self,
        gw_id: str,
        comfort: float,
        reduced: float,
        old_comfort: Optional[float],
        old_reduced: Optional[float],
    ) -> None:
        """Async set Bsb temperature"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.Bsb.value}/{gw_id}/dhwTemp",
            {
                "new": {
                    "comf": comfort,
                    "econ": reduced,
                },
                "old": {
                    "comf": old_comfort,
                    "econ": old_reduced,
                },
            },
        )

    async def async_set_bsb_zone_temperature(
        self,
        gw_id: str,
        zone: int,
        comfort: float,
        reduced: float,
        old_comfort: Optional[float],
        old_reduced: Optional[float],
        is_cooling: bool,
    ) -> None:
        """Async set Bsb zone temperature"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_BSB_ZONES}/{gw_id}/{zone}/temperatures?isCooling={is_cooling}",
            {
                "new": {
                    "comf": comfort,
                    "econ": reduced,
                },
                "old": {
                    "comf": old_comfort,
                    "econ": old_reduced,
                },
            },
        )

    async def async_set_nous_boost(self, gw_id: str, boost: bool) -> None:
        """ "Set Nous boost"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/boost",
            boost,
        )

    async def async_set_evo_eco_mode(self, gw_id: str, eco_mode: bool) -> None:
        """Async set Velis Evo eco mode"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/switchEco",
            eco_mode,
        )

    async def async_set_lux_power_option(self, gw_id: str, power_option: bool) -> None:
        """Set Velis Lux2 power option"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Med.value}/{gw_id}/switchPowerOption",
            power_option,
        )

    async def async_set_velis_power(
        self, plant_data: PlantData, gw_id: str, power: bool
    ) -> None:
        """Async set Velis power"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}/switch",
            power,
        )

    async def async_set_velis_plant_setting(
        self,
        plant_data: PlantData,
        gw_id: str,
        setting: str,
        value: float,
        old_value: float,
    ) -> None:
        """Async set Velis Evo plant setting"""
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{plant_data.value}/{gw_id}/plantSettings",
            {setting: {"new": value, "old": old_value}},
        )

    async def async_get_thermostat_time_progs(
        self, gw_id: str, zone: int, umsys: str
    ) -> Optional[dict[str, Any]]:
        """Async get thermostat time programs"""
        return await self._async_get(
            f"{self.__api_url}{ARISTON_REMOTE}/{ARISTON_TIME_PROGS}/{gw_id}/ChZn{zone}?umsys={umsys}",
        )

    async def async_set_holiday(
        self,
        gw_id: str,
        holiday_end_date: Optional[str],
    ) -> None:
        """Async set holidays"""

        await self._async_post(
            f"{self.__api_url}{ARISTON_REMOTE}/{PlantData.PD}/{gw_id}/holiday",
            {
                "new": holiday_end_date,
            },
        )

    async def async_set_velis_slp_holiday(
        self,
        gw_id: str,
        holiday_end_date: Optional[str],
    ) -> None:
        """Async set holiday on a Velis Slp (Nuos) device.

        Pass an ISO-formatted end date string to schedule the holiday, or
        ``None`` to clear it.
        """
        await self._async_post(
            f"{self.__api_url}{ARISTON_VELIS}/{PlantData.Slp.value}/{gw_id}/holiday",
            {
                "new": holiday_end_date,
            },
        )

    async def async_get_bus_errors(self, gw_id: str) -> list[Any]:
        """Async get bus errors"""
        bus_errors = await self._async_get(
            f"{self.__api_url}{ARISTON_BUS_ERRORS}?gatewayId={gw_id}&blockingOnly=False&culture=en-US"
        )
        if bus_errors is not None:
            return list(bus_errors)
        return []

    async def __async_request(
        self,
        method: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
        body: Any = None,
        is_retry: bool = False,
        timeout_seconds: int = 30,
        rate_limit_retry: bool = False,
        *,
        retry_on_http_500: bool = True,
        retry_on_http_429: bool = True,
    ) -> Optional[dict[str, Any]]:
        """Async request with aiohttp"""
        if not rate_limit_retry and time.time() < self._blocked_until:
            raise self._rate_limit_exception(
                "Rate limited; skipping request until the block window ends"
            )
        headers: dict[str, Any] = {
            "User-Agent": self.__user_agent,
            "ar.authToken": self.__token,
        }

        _log_request(method, path, params)

        # GALEVO property batches can take longer than other API requests.
        timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            response = await session.request(
                method, path, params=params, json=body, headers=headers
            )

            if not response.ok:
                if _LOGGER.isEnabledFor(logging.DEBUG):
                    _LOGGER.debug(
                        "HTTP %s for %s %s",
                        response.status,
                        method,
                        _redact_log_url(path),
                    )
                match response.status:
                    case 405:
                        if not is_retry:
                            if await self.async_connect():
                                return await self.__async_request(
                                    method,
                                    path,
                                    params,
                                    body,
                                    is_retry=True,
                                    timeout_seconds=timeout_seconds,
                                    retry_on_http_500=retry_on_http_500,
                                    retry_on_http_429=retry_on_http_429,
                                )
                            raise ConnectionException(
                                "Login failed (password changed?)"
                            )
                        raise ConnectionException("Invalid token")
                    case 404:
                        return None
                    case 429:
                        return await self.__async_handle_rate_limit(
                            response,
                            is_retry,
                            method,
                            path,
                            params,
                            body,
                            timeout_seconds,
                            retry_on_http_500=retry_on_http_500,
                            retry_on_http_429=retry_on_http_429,
                        )
                    case 500 if not retry_on_http_500:
                        raise ConnectionException(response.status)
                    case _:
                        if not is_retry:
                            await asyncio.sleep(5)
                            return await self.__async_request(
                                method,
                                path,
                                params,
                                body,
                                is_retry=True,
                                timeout_seconds=timeout_seconds,
                                retry_on_http_500=retry_on_http_500,
                                retry_on_http_429=retry_on_http_429,
                            )
                        raise ConnectionException(response.status)

            if time.time() >= self._blocked_until:
                self._rate_limit_streak = 0
            if response.content_length and response.content_length > 0:
                json = await _async_read_response_json(
                    response, "Ariston API response is not JSON"
                )
                _log_response_json(json)
                return json

            return None

    async def _async_post(
        self,
        path: str,
        body: Any,
        timeout_seconds: int = 30,
        *,
        retry_on_http_500: bool = True,
        retry_on_http_429: bool = True,
    ) -> Any:
        """Async POST request"""
        return await self.__async_request(
            "POST",
            path,
            None,
            body,
            timeout_seconds=timeout_seconds,
            retry_on_http_500=retry_on_http_500,
            retry_on_http_429=retry_on_http_429,
        )

    async def __async_handle_rate_limit(
        self,
        response,
        is_retry: bool,
        method: str,
        path: str,
        params: Optional[dict[str, Any]],
        body: Any,
        timeout_seconds: int,
        *,
        retry_on_http_500: bool,
        retry_on_http_429: bool,
    ) -> Optional[dict[str, Any]]:
        """Record the shared deadline and wait to retry if allowed."""
        try:
            content = await response.content.read()
        except (asyncio.TimeoutError, aiohttp.ClientPayloadError):
            if retry_on_http_429:
                raise
            content = b""
        headers = getattr(response, "headers", None)
        retry_plan = self._prepare_rate_limit_retry(
            content, headers, is_retry, retry_on_http_429=retry_on_http_429
        )
        if retry_plan is not None:
            wait_seconds, epoch = retry_plan
            await asyncio.sleep(wait_seconds)
            if self._claim_rate_limit_retry(epoch):
                try:
                    return await self.__async_request(
                        method,
                        path,
                        params,
                        body,
                        is_retry=True,
                        timeout_seconds=timeout_seconds,
                        rate_limit_retry=True,
                        retry_on_http_500=retry_on_http_500,
                        retry_on_http_429=retry_on_http_429,
                    )
                finally:
                    self._rate_limit_retry_in_flight = False
        raise self._rate_limit_exception(content)

    async def _async_get(
        self,
        path: str,
        params: Optional[dict[str, Any]] = None,
        *,
        retry_on_http_500: bool = True,
    ) -> Any:
        """Async GET request"""
        return await self.__async_request(
            "GET", path, params, None, retry_on_http_500=retry_on_http_500
        )
