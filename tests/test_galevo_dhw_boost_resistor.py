"""Behavioral tests for Galevo DHW boost, resistor, weather and program temperatures."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from ariston.ariston_api import AristonAPI
from ariston.const import (
    DeviceAttribute,
    DeviceFeatures,
    DeviceProperties,
    PropertyType,
    ZoneAttribute,
)
from ariston.galevo_device import AristonGalevoDevice

PROGRAM_TEMPERATURES = (
    (
        DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP,
        "dhw_program_comfort_temp",
    ),
    (
        DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP,
        "dhw_program_economy_temp",
    ),
    (
        DeviceProperties.BUFFER_TIME_PROG_COMFORT_HEATING_TEMP,
        "buffer_program_comfort_heating_temp",
    ),
    (
        DeviceProperties.BUFFER_TIME_PROG_ECONOMY_HEATING_TEMP,
        "buffer_program_economy_heating_temp",
    ),
)


class GalevoDhwBoostResistorTests(unittest.TestCase):
    def make_device(self, items):
        api = Mock()
        api.async_set_property = AsyncMock()
        device = AristonGalevoDevice(api, {DeviceAttribute.GW: "gw-1"})
        device.features = {DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}]}
        device.data = {"items": items}
        return device

    def item(self, item_id, value, **extra):
        return {"id": item_id, PropertyType.ZONE: 0, PropertyType.VALUE: value, **extra}

    def test_properties_request_resistor_and_dhw_boost(self):
        items = AristonAPI.get_items({DeviceFeatures.ZONES: []})

        self.assertIn({"id": "IsResistorOn", "zn": 0}, items)
        self.assertIn({"id": "IsDhwBoost", "zn": 0}, items)

    def test_resistor_and_dhw_boost_values(self):
        device = self.make_device(
            [
                self.item(DeviceProperties.IS_RESISTOR_ON, 1),
                self.item(DeviceProperties.IS_DHW_BOOST, 0),
            ]
        )

        self.assertTrue(device.is_resistor_on_value)
        self.assertFalse(device.is_dhw_boost_on_value)

    def test_dhw_boost_setters_send_one_or_zero(self):
        for boost_on, value in ((True, 1.0), (False, 0.0)):
            with self.subTest(boost_on=boost_on):
                sync = self.make_device([self.item(DeviceProperties.IS_DHW_BOOST, 0.5)])
                async_ = self.make_device([self.item(DeviceProperties.IS_DHW_BOOST, 0.5)])

                sync.set_dhw_boost(boost_on)
                asyncio.run(async_.async_set_dhw_boost(boost_on))

                sync.api.set_property.assert_called_once_with(
                    "gw-1", 0, sync.features, "IsDhwBoost", value, 0.5, "si"
                )
                async_.api.async_set_property.assert_awaited_once_with(
                    "gw-1", 0, async_.features, "IsDhwBoost", value, 0.5, "si"
                )

    def test_weather_value_names_known_codes_only(self):
        for raw, expected in (
            (3, "CLOUDY"),
            ("129", "CLEAR_BY_NIGHT"),
            (0, "UNAVAILABLE"),
            (77, None),
            (None, None),
            ("sunny", None),
        ):
            with self.subTest(raw=raw):
                device = self.make_device([self.item(DeviceProperties.WEATHER, raw)])

                self.assertEqual(device.weather_value, expected)

    def test_program_temperature_limits_values_and_setters(self):
        for item_id, name in PROGRAM_TEMPERATURES:
            with self.subTest(item=item_id):
                row = self.item(item_id, "45.5", **{PropertyType.MIN: 20, PropertyType.MAX: 65})
                sync = self.make_device([dict(row)])
                async_ = self.make_device([dict(row)])

                self.assertEqual(getattr(sync, f"{name}_value"), 45.5)
                self.assertEqual(getattr(sync, f"{name}_min"), 20)
                self.assertEqual(getattr(sync, f"{name}_max"), 65)

                getattr(sync, f"set_{name}")(50)
                asyncio.run(getattr(async_, f"async_set_{name}")(48))

                sync.api.set_property.assert_called_once_with(
                    "gw-1", 0, sync.features, item_id, 50, "45.5", "si"
                )
                async_.api.async_set_property.assert_awaited_once_with(
                    "gw-1", 0, async_.features, item_id, 48, "45.5", "si"
                )

    def test_buffer_program_temperatures_reject_invalid_values(self):
        for raw in ("nan", True, None):
            with self.subTest(raw=raw):
                device = self.make_device(
                    [self.item(DeviceProperties.BUFFER_TIME_PROG_COMFORT_HEATING_TEMP, raw)]
                )

                self.assertIsNone(device.buffer_program_comfort_heating_temp_value)


if __name__ == "__main__":
    unittest.main()
