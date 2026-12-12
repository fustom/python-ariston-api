"""Behavioral tests for Galevo property access and controls."""

import asyncio
import unittest
from datetime import date
from unittest.mock import AsyncMock, Mock, patch

from ariston.ariston_api import AristonAPI, ConnectionException
from ariston.const import (
    ConsumptionProperties,
    ConsumptionTimeInterval,
    ConsumptionType,
    Currency,
    CustomDeviceFeatures,
    DeviceAttribute,
    DeviceFeatures,
    DeviceProperties,
    GasEnergyUnit,
    GasType,
    GalevoDeviceAttribute,
    MenuItemNames,
    PlantMode,
    PropertyType,
    ThermostatProperties,
    ZoneAttribute,
    ZoneMode,
)
from ariston.galevo_device import AristonGalevoDevice


class AristonGalevoDeviceTests(unittest.TestCase):
    def test_hybrid_menu_values_supply_flow_temperature_and_feature_flags(self):
        device = self.make_device()
        device.attributes[GalevoDeviceAttribute.HYBRID_SYS] = True
        for item in device.data["items"]:
            if item["id"] == DeviceProperties.CH_FLOW_TEMP:
                item[PropertyType.VALUE] = None
                item[PropertyType.UNIT] = None

        device.menu_items.extend(
            [
                {
                    "id": MenuItemNames.CH_FLOW_TEMP_SYSTEM.value,
                    PropertyType.VALUE: 28,
                    PropertyType.UNIT: "°C",
                },
                {
                    "id": MenuItemNames.HP_WATER_FLOW_TEMP.value,
                    PropertyType.VALUE: 27,
                    PropertyType.UNIT: "°C",
                },
                {
                    "id": MenuItemNames.CH_FLOW_TEMP_BOILER.value,
                    PropertyType.VALUE: 49,
                    PropertyType.UNIT: "°C",
                },
                {
                    "id": MenuItemNames.GAS_POWER.value,
                    PropertyType.VALUE: 0,
                    PropertyType.UNIT: "kW",
                },
                {
                    "id": MenuItemNames.PUMP_MODULATION.value,
                    PropertyType.VALUE: 0,
                    PropertyType.UNIT: "%",
                },
                {
                    "id": MenuItemNames.DHW_FLOW_RATE.value,
                    PropertyType.VALUE: 3276,
                    PropertyType.UNIT: "l/min",
                },
            ]
        )

        device._update_state()

        self.assertEqual(device.ch_flow_temp_value, 28)
        self.assertEqual(device.ch_flow_temp_unit, "°C")
        self.assertTrue(
            device.custom_features[str(MenuItemNames.HP_WATER_FLOW_TEMP.value)]
        )
        self.assertTrue(
            device.custom_features[str(MenuItemNames.CH_FLOW_TEMP_BOILER.value)]
        )
        self.assertTrue(device.custom_features[str(MenuItemNames.GAS_POWER.value)])
        self.assertTrue(
            device.custom_features[str(MenuItemNames.PUMP_MODULATION.value)]
        )
        self.assertFalse(
            device.custom_features[str(MenuItemNames.DHW_FLOW_RATE.value)]
        )

    def test_async_update_requests_hybrid_menu_items_only_for_hybrid_devices(self):
        device = self.make_device()
        device.attributes["hybrSys"] = True
        device.features = {}
        device.api.async_get_features_for_device = AsyncMock(
            return_value={DeviceFeatures.HYBRID_SYS: True}
        )
        device.api.async_get_properties = AsyncMock(return_value=self.make_data())
        device.api.async_get_menu_items = AsyncMock(return_value=device.menu_items)

        asyncio.run(device.async_update_state())

        device.api.async_get_menu_items.assert_awaited_once_with(
            "gw-1", include_hybrid_items=True
        )

        device.features[DeviceFeatures.HYBRID_SYS] = False
        device.attributes[GalevoDeviceAttribute.HYBRID_SYS] = True
        device.api.async_get_menu_items.reset_mock()
        asyncio.run(device.async_update_state())
        device.api.async_get_menu_items.assert_awaited_once_with(
            "gw-1", include_hybrid_items=False
        )

    def test_sync_update_requests_hybrid_menu_items_from_features(self):
        device = self.make_device()
        device.attributes["hybrSys"] = True
        device.features = {}
        device.api.get_features_for_device.return_value = {
            DeviceFeatures.HYBRID_SYS: True
        }
        device.api.get_properties.return_value = self.make_data()
        device.api.get_menu_items.return_value = device.menu_items

        device.update_state()

        device.api.get_menu_items.assert_called_once_with(
            "gw-1", include_hybrid_items=True
        )

    def test_dhw_program_temperatures_are_typed_and_optional(self):
        device = self.make_device()
        device._set_item_by_id(DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, "52.5")
        device._set_item_by_id(DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP, 0)

        self.assertEqual(device.dhw_program_comfort_temp_value, 52.5)
        self.assertEqual(device.dhw_program_economy_temp_value, 0.0)
        self.assertEqual(device.dhw_program_comfort_temp_unit, "°C")
        self.assertEqual(device.dhw_program_economy_temp_unit, "°C")
        device._update_state()
        self.assertTrue(device.custom_features[DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP])
        self.assertTrue(device.custom_features[DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP])

        for item in device.data["items"]:
            if item["id"] == DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP:
                item[PropertyType.VALUE] = "nan"
            elif item["id"] == DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP:
                item[PropertyType.VALUE] = None
        device._update_state()
        self.assertIsNone(device.dhw_program_comfort_temp_value)
        self.assertIsNone(device.dhw_program_economy_temp_value)
        self.assertFalse(device.custom_features[DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP])
        self.assertFalse(device.custom_features[DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP])

        device._set_item_by_id(DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, True)
        self.assertIsNone(device.dhw_program_comfort_temp_value)

        device.data["items"] = [
            item for item in device.data["items"]
            if item["id"] != DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP
        ]
        self.assertIsNone(device.dhw_program_economy_temp_value)
        device._set_item_by_id(DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, 45)
        next(
            item for item in device.data["items"]
            if item["id"] == DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP
        )[PropertyType.UNIT] = "%"
        device._update_state()
        self.assertFalse(device.custom_features[DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP])

    def test_update_state_sets_has_cooling_from_the_plant_mode_options(self):
        cases = {
            "all modes": ([mode.value for mode in PlantMode], True),
            "cooling only": ([PlantMode.COOLING_ONLY.value], True),
            "no cooling mode": (
                [PlantMode.SUMMER.value, PlantMode.WINTER.value, PlantMode.OFF.value],
                False,
            ),
        }
        for name, (options, has_cooling) in cases.items():
            with self.subTest(name):
                device = self.make_device()
                self.plant_mode_item(device)[PropertyType.OPTIONS] = options
                device._update_state()
                self.assertIs(
                    device.custom_features[CustomDeviceFeatures.HAS_COOLING],
                    has_cooling,
                )

        device = self.make_device()
        device.data["items"].remove(self.plant_mode_item(device))
        device._update_state()
        self.assertNotIn(CustomDeviceFeatures.HAS_COOLING, device.custom_features)

    def plant_mode_item(self, device):
        return next(
            item
            for item in device.data["items"]
            if item["id"] == DeviceProperties.PLANT_MODE
        )

    def make_device(self, metric=True):
        api = Mock()
        device = AristonGalevoDevice(
            api,
            {DeviceAttribute.GW: "gw-1", DeviceAttribute.HPMP_SYS: True},
            is_metric=metric,
            language_tag="pt-PT",
        )
        device.features = {
            DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1, ZoneAttribute.NAME: "Living"}]
        }
        device.data = self.make_data()
        device.menu_items = [
            {"id": MenuItemNames.SIGNAL_STRENGTH.value, PropertyType.VALUE: 4, PropertyType.UNIT: "%"},
            {"id": MenuItemNames.CH_RETURN_TEMP.value, PropertyType.VALUE: 38, PropertyType.UNIT: "°C"},
        ]
        return device

    def make_data(self):
        items = []
        for item in DeviceProperties:
            row = {
                "id": item.value,
                PropertyType.ZONE: 0,
                PropertyType.VALUE: 1,
                PropertyType.MIN: 0,
                PropertyType.MAX: 99,
                PropertyType.STEP: 0.5,
                PropertyType.DECIMALS: 1,
                PropertyType.UNIT: "°C",
                PropertyType.OPTIONS: [mode.value for mode in PlantMode],
                PropertyType.OPT_TEXTS: [mode.name for mode in PlantMode],
                PropertyType.EXPIRES_ON: "2026-12-31",
            }
            if item is DeviceProperties.PLANT_MODE:
                row[PropertyType.VALUE] = PlantMode.WINTER.value
            elif item is DeviceProperties.DHW_MODE:
                row[PropertyType.VALUE] = 1
                row[PropertyType.OPTIONS] = [0, 1]
                row[PropertyType.OPT_TEXTS] = ["Off", "On"]
            elif item is DeviceProperties.HYBRID_MODE:
                row[PropertyType.VALUE] = 1
                row[PropertyType.OPTIONS] = [0, 1]
                row[PropertyType.OPT_TEXTS] = ["Eco", "Auto"]
            elif item is DeviceProperties.BUFFER_CONTROL_MODE:
                row[PropertyType.VALUE] = 0
                row[PropertyType.OPTIONS] = [0, 1]
                row[PropertyType.OPT_TEXTS] = ["Disabled", "Enabled"]
            items.append(row)

        for item in ThermostatProperties:
            row = {
                "id": item.value,
                PropertyType.ZONE: 1,
                PropertyType.VALUE: 1,
                PropertyType.MIN: 10,
                PropertyType.MAX: 30,
                PropertyType.STEP: 0.5,
                PropertyType.DECIMALS: 1,
                PropertyType.UNIT: "°C",
                PropertyType.OPTIONS: [mode.value for mode in ZoneMode],
                PropertyType.OPT_TEXTS: [mode.name for mode in ZoneMode],
            }
            if item is ThermostatProperties.ZONE_MODE:
                row[PropertyType.VALUE] = ZoneMode.MANUAL.value
            items.append(row)
        return {"items": items}

    def test_zone_numbers_includes_only_visible_zones(self):
        device = self.make_device()
        hidden_zone = {ZoneAttribute.NUM: 2, ZoneAttribute.IS_HIDDEN: True}
        device.features[DeviceFeatures.ZONES] = [
            {ZoneAttribute.NUM: 1, ZoneAttribute.IS_HIDDEN: False},
            hidden_zone,
            {ZoneAttribute.NUM: 3},
        ]

        self.assertEqual(device.zone_numbers, [1, 3])

        device.features[DeviceFeatures.ZONES] = [hidden_zone]
        self.assertEqual(device.zone_numbers, [])

    def test_metadata_properties_zone_controls_and_item_lookup_defaults(self):
        device = self.make_device()
        self.assertTrue(device.plant_mode_supported)
        self.assertEqual(device.consumption_type, "Ch%2CCooling")
        self.assertEqual(device.umsys, "si")
        self.assertEqual(device.language_tag, "pt-PT")
        self.assertEqual(device.zones, device.features[DeviceFeatures.ZONES])
        self.assertEqual(device.zone_numbers, [1])
        self.assertEqual(device.water_heater_current_temperature, 1)
        device._set_item_by_id(DeviceProperties.DHW_TEMP, 48)
        device._set_item_by_id(DeviceProperties.DHW_STORAGE_TEMPERATURE, 62)
        self.assertEqual(device.water_heater_current_temperature, 48)
        device.custom_features[DeviceProperties.DHW_STORAGE_TEMPERATURE] = True
        self.assertEqual(device.water_heater_current_temperature, 62)
        device.custom_features[DeviceProperties.DHW_STORAGE_TEMPERATURE] = False
        self.assertEqual(device.water_heater_minimum_temperature, 0)
        self.assertEqual(device.water_heater_maximum_temperature, 99)
        self.assertEqual(device.water_heater_target_temperature, 48)
        self.assertEqual(device.water_heater_temperature_decimals, 1)
        self.assertEqual(device.water_heater_temperature_unit, "°C")
        self.assertEqual(device.water_heater_temperature_step, 0.5)
        self.assertEqual(device.water_heater_mode_operation_texts, ["Off", "On"])
        self.assertEqual(device.water_heater_mode_options, [0, 1])
        self.assertEqual(device.water_heater_mode_value, 1)
        self.assertEqual(device.get_zone_heat_request_value(1), 1)
        self.assertEqual(device.get_zone_economy_temp_value(1), 1)
        self.assertTrue(device.is_plant_in_heat_mode)
        self.assertFalse(device.is_plant_in_cool_mode)
        self.assertTrue(device.is_zone_in_manual_mode(1))
        self.assertFalse(device.is_zone_in_time_program_mode(1))
        self.assertTrue(device.is_zone_mode_options_contains_manual(1))
        self.assertTrue(device.is_zone_mode_options_contains_time_program(1))
        self.assertTrue(device.is_zone_mode_options_contains_off(1))
        self.assertTrue(device.is_plant_mode_options_contains_off)
        self.assertTrue(device.is_plant_mode_options_contains_cooling)
        self.assertEqual(device.holiday_expires_on, "2026-12-31")
        self.assertEqual(device.automatic_thermoregulation, 1)
        self.assertEqual(device.heating_circuit_pressure_value, 1)
        self.assertEqual(device.heating_circuit_pressure_unit, "°C")
        self.assertEqual(device.hybrid_mode, "Auto")
        self.assertEqual(device.hybrid_mode_value, 1)
        self.assertEqual(device.hybrid_mode_options, [0, 1])
        self.assertEqual(device.hybrid_mode_opt_texts, ["Eco", "Auto"])
        self.assertEqual(device.buffer_control_mode, "Disabled")
        self.assertEqual(device.buffer_control_mode_value, 0)
        self.assertEqual(device.buffer_control_mode_options, [0, 1])
        self.assertEqual(device.buffer_control_mode_opt_texts, ["Disabled", "Enabled"])
        self.assertEqual(device.is_quiet_value, 1)
        self.assertEqual(device.ch_flow_setpoint_temp_value, 1)
        self.assertEqual(device.ch_flow_temp_value, 1)
        self.assertEqual(device.outside_temp_value, 1)
        self.assertEqual(device.outside_temp_unit, "°C")
        self.assertEqual(device.ch_flow_setpoint_temp_unit, "°C")
        self.assertEqual(device.ch_flow_temp_unit, "°C")
        self.assertEqual(device.is_flame_on_value, 1)
        self.assertEqual(device.is_heating_pump_on_value, 1)
        self.assertEqual(device.holiday_mode_value, 1)
        self.assertEqual(device.get_zone_mode(1), ZoneMode.MANUAL)
        self.assertEqual(device.get_zone_mode_options(1), [mode.value for mode in ZoneMode])
        self.assertEqual(device.plant_mode, PlantMode.WINTER)
        self.assertEqual(device.plant_mode_options, [mode.value for mode in PlantMode])
        self.assertEqual(device.plant_mode_opt_texts, [mode.name for mode in PlantMode])
        self.assertEqual(device.plant_mode_text, PlantMode.WINTER.name)
        plant_mode_item = next(
            item for item in device.data["items"] if item["id"] == DeviceProperties.PLANT_MODE
        )
        plant_mode_item[PropertyType.VALUE] = PlantMode.UNDEFINED.value
        plant_mode_item[PropertyType.OPTIONS] = [
            mode.value for mode in PlantMode if mode is not PlantMode.UNDEFINED
        ]
        self.assertEqual(device.plant_mode_text, PlantMode.UNDEFINED.name)
        self.assertEqual(device.signal_strength_value, 4)
        self.assertEqual(device.signal_strength_unit, "%")
        self.assertEqual(device.ch_return_temp_value, 38)
        self.assertEqual(device.ch_return_temp_unit, "°C")
        self.assertEqual(device.get_measured_temp_unit(1), "°C")
        self.assertEqual(device.get_measured_temp_decimals(1), 1)
        self.assertEqual(device.get_measured_temp_value(1), 1)
        self.assertEqual(device.get_comfort_temp_min(1), 10)
        self.assertEqual(device.get_comfort_temp_max(1), 30)
        self.assertEqual(device.get_comfort_temp_step(1), 0.5)
        self.assertEqual(device.get_comfort_temp_value(1), 1)
        self.assertEqual(device.get_target_temp_step(1), 0.5)
        self.assertEqual(device.get_target_temp_value(1), 1)

        for property_name in (
            "get_heating_flow_offset_value",
            "get_heating_flow_offset_unit",
            "get_heating_flow_offset_step",
            "get_heating_flow_offset_max",
            "get_heating_flow_offset_min",
            "get_heating_flow_offset_decimals",
            "get_heating_flow_temp_value",
            "get_heating_flow_temp_unit",
            "get_heating_flow_temp_step",
            "get_heating_flow_temp_max",
            "get_heating_flow_temp_min",
            "get_heating_flow_temp_decimals",
        ):
            with self.subTest(property_name=property_name):
                self.assertIsNotNone(getattr(device, property_name)(1))

        self.assertEqual(device._get_item_by_id("missing", PropertyType.VALUE), None)
        self.assertEqual(device._get_item_by_id("missing", PropertyType.VALUE, default=7), 7)
        self.assertIsNone(device._get_menu_item_by_id(-1, PropertyType.VALUE))
        device.data["items"].append({"id": "Other", PropertyType.ZONE: 2, PropertyType.VALUE: 9})
        self.assertIsNone(device._get_item_by_id("Other", PropertyType.VALUE, 1))

        us_device = self.make_device(metric=False)
        self.assertEqual(us_device.umsys, "us")
        us_device.custom_features[CustomDeviceFeatures.HAS_DHW] = False
        self.assertEqual(us_device.consumption_type, "Ch%2CCooling")

    def test_features_state_updates_and_sync_async_control_commands(self):
        device = self.make_device()
        device.features = {DeviceFeatures.HAS_BOILER: True, DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}]}
        device._get_features()
        self.assertTrue(device.custom_features[CustomDeviceFeatures.HAS_DHW])
        device.api.get_features_for_device.return_value = {DeviceFeatures.DHW_PROG_SUPPORTED: True}
        device.api.get_properties.return_value = self.make_data()
        device.api.get_menu_items.return_value = device.menu_items
        device.get_features()
        self.assertTrue(device.custom_features[CustomDeviceFeatures.HAS_DHW])
        device.update_state()
        self.assertTrue(device.custom_features[CustomDeviceFeatures.HAS_OUTSIDE_TEMP])
        self.assertTrue(device.custom_features[DeviceProperties.DHW_STORAGE_TEMPERATURE])
        self.assertTrue(device.custom_features[DeviceProperties.CH_FLOW_TEMP])
        self.assertTrue(device.custom_features[DeviceProperties.IS_QUIET])

        device.set_water_heater_temperature(54)
        device.set_water_heater_operation_mode("On")
        device.set_automatic_thermoregulation(False)
        device.set_hybrid_mode("Eco")
        device.set_buffer_control_mode("Enabled")
        device.set_is_quiet(False)
        device.set_plant_mode(PlantMode.COOLING)
        device.set_zone_mode(ZoneMode.TIME_PROGRAM, 1)
        device.set_comfort_temp(22, 1)
        device.set_heating_flow_temp(35, 1)
        device.set_heating_flow_offset(2, 1)
        device.set_holiday(date(2026, 12, 25))
        self.assertEqual(device.api.set_property.call_count, 11)
        self.assertTrue(device.data["items"])
        self.assertTrue(device.api.set_holiday.called)
        self.assertTrue(device.holiday_mode_value)
        self.assertEqual(device.holiday_expires_on, "2026-12-25T00:00:00")

        no_features = self.make_device()
        no_features.features = {}
        no_features.api.get_features_for_device.return_value = {
            DeviceFeatures.DHW_MODE_CHANGEABLE: True,
            DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}],
        }
        no_features.api.get_properties.return_value = self.make_data()
        no_features.api.get_menu_items.return_value = no_features.menu_items
        no_features.update_state()
        no_features.api.get_features_for_device.assert_called_once_with("gw-1")

        device.api.async_get_features_for_device = AsyncMock(return_value={DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}]})
        device.api.async_get_properties = AsyncMock(return_value=self.make_data())
        device.api.async_get_menu_items = AsyncMock(return_value=device.menu_items)
        device.api.async_set_property = AsyncMock()
        device.api.async_set_holiday = AsyncMock()

        async def async_updates():
            await device.async_get_features()
            await device.async_update_state()
            await device.async_set_water_heater_temperature(53)
            await device.async_set_water_heater_operation_mode("Off")
            await device.async_set_automatic_thermoregulation(True)
            await device.async_set_hybrid_mode("Auto")
            await device.async_set_buffer_control_mode("Disabled")
            await device.async_set_is_quiet(True)
            await device.async_set_plant_mode(PlantMode.WINTER)
            await device.async_set_zone_mode(ZoneMode.MANUAL, 1)
            await device.async_set_comfort_temp(21, 1)
            await device.async_set_heating_flow_temp(36, 1)
            await device.async_set_heating_flow_offset(3, 1)
            await device.async_set_holiday(date(2026, 12, 31))

        asyncio.run(async_updates())
        self.assertEqual(device.api.async_set_property.await_count, 11)
        self.assertEqual(device.holiday_expires_on, "2026-12-31T00:00:00")

        async_no_features = self.make_device()
        async_no_features.features = {}
        async_no_features.api.async_get_features_for_device = AsyncMock(return_value={
            DeviceFeatures.DHW_PROG_SUPPORTED: True,
            DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}],
        })
        async_no_features.api.async_get_properties = AsyncMock(return_value=self.make_data())
        async_no_features.api.async_get_menu_items = AsyncMock(return_value=async_no_features.menu_items)

        async def refresh_without_features():
            await async_no_features.async_update_state()

        asyncio.run(refresh_without_features())
        async_no_features.api.async_get_features_for_device.assert_awaited_once_with("gw-1")

    # Plants list only the modes they offer, so option values can have gaps.
    OPTION_SETTER_CASES = (
        (
            "set_water_heater_operation_mode",
            "water_heater_current_mode_text",
            DeviceProperties.DHW_MODE,
            [0, 1, 2],
            ["Disabled", "Time Based", "Always active"],
            "Always active",
            2,
        ),
        (
            "set_water_heater_operation_mode",
            "water_heater_current_mode_text",
            DeviceProperties.DHW_MODE,
            [0, 1, 2, 5],
            ["Disabled", "Time Based", "Always active", "Green"],
            "Green",
            5,
        ),
        (
            "set_hybrid_mode",
            "hybrid_mode",
            DeviceProperties.HYBRID_MODE,
            [0, 2, 3],
            ["Auto", "Only HP", "Emergency only boiler"],
            "Only HP",
            2,
        ),
        (
            "set_buffer_control_mode",
            "buffer_control_mode",
            DeviceProperties.BUFFER_CONTROL_MODE,
            [0, 2],
            ["Disabled", "Always active"],
            "Always active",
            2,
        ),
    )

    def make_device_with_options(self, item_id, options, opt_texts):
        device = self.make_device()
        item = next(row for row in device.data["items"] if row["id"] == item_id)
        item[PropertyType.VALUE] = options[0]
        item[PropertyType.OPTIONS] = options
        item[PropertyType.OPT_TEXTS] = opt_texts
        return device

    def test_option_setters_send_option_value_not_text_position(self):
        for case in self.OPTION_SETTER_CASES:
            setter, getter, item_id, options, opt_texts, text, value = case
            with self.subTest(setter=setter, options=options):
                device = self.make_device_with_options(item_id, options, opt_texts)

                getattr(device, setter)(text)

                device.api.set_property.assert_called_once_with(
                    "gw-1", 0, device.features, item_id, value, options[0], "si"
                )
                self.assertEqual(getattr(device, getter), text)

    def test_async_option_setters_send_option_value_not_text_position(self):
        for case in self.OPTION_SETTER_CASES:
            setter, getter, item_id, options, opt_texts, text, value = case
            with self.subTest(setter=f"async_{setter}", options=options):
                device = self.make_device_with_options(item_id, options, opt_texts)
                device.api.async_set_property = AsyncMock()

                asyncio.run(getattr(device, f"async_{setter}")(text))

                device.api.async_set_property.assert_awaited_once_with(
                    "gw-1", 0, device.features, item_id, value, options[0], "si"
                )
                self.assertEqual(getattr(device, getter), text)

    def test_menu_http_500_and_550_preserve_previous_items_and_refresh_state(self):
        for status in (500, 550):
            with self.subTest(status=status):
                device = self.make_device()
                previous_menu_items = list(device.menu_items)
                fresh_data = self.make_data()
                fresh_data["items"][0][PropertyType.VALUE] = 42
                device.api.async_get_properties = AsyncMock(return_value=fresh_data)
                device.api.async_get_menu_items = AsyncMock(
                    side_effect=ConnectionException(status)
                )

                async def refresh():
                    await device.async_update_state()

                with self.assertLogs("ariston.galevo_device", level="WARNING"):
                    asyncio.run(refresh())

                self.assertEqual(device.data, fresh_data)
                self.assertEqual(device.menu_items, previous_menu_items)
                self.assertEqual(device.signal_strength_value, 4)

    def _assert_async_refresh_data(self, device, api, requested_items, transport_patch):
        async def refresh():
            with (
                patch.object(api, "get_items", return_value=requested_items),
                transport_patch,
                patch.object(api, "async_get_menu_items", new=AsyncMock(return_value=[])),
            ):
                await device.async_update_state()

        asyncio.run(refresh())
        self.assertEqual(
            [item["id"] for item in device.data["items"]],
            [item["id"] for item in requested_items],
        )

    def test_async_update_state_recovers_from_property_batch_failures(self):
        for failure in (ConnectionException(500), asyncio.TimeoutError()):
            with self.subTest(failure=type(failure).__name__):
                device = self.make_device()
                api = AristonAPI("user", "password")
                device.api = api
                requested_items = DeviceProperties.list(0)[:3]

                async def post(path, body, **kwargs):
                    if len(body["items"]) > 2:
                        raise failure
                    return {
                        "items": [
                            {"id": item["id"], "zn": item["zn"], "value": 1}
                            for item in body["items"]
                        ]
                    }

                self._assert_async_refresh_data(
                    device,
                    api,
                    requested_items,
                    patch.object(api, "_async_post", new=AsyncMock(side_effect=post)),
                )

    def test_async_update_state_accepts_slow_properties_response(self):
        device = self.make_device()
        api = AristonAPI("user", "password")
        device.api = api
        requested_items = DeviceProperties.list(0)[:3]

        class SlowResponse:
            ok = True
            content_length = 1

            async def json(self):
                return {
                    "items": [
                        {"id": item["id"], "zn": item["zn"], "value": 1}
                        for item in requested_items
                    ]
                }

        class SlowSession:
            def __init__(self, timeout):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc_value, traceback):
                pass

            async def request(self, *args, **kwargs):
                if self.timeout.total < 37.8:
                    raise asyncio.TimeoutError
                return SlowResponse()

        self._assert_async_refresh_data(
            device,
            api,
            requested_items,
            patch("ariston.ariston_api.aiohttp.ClientSession", SlowSession),
        )

    def test_menu_http_failure_on_first_refresh_and_recovery(self):
        device = self.make_device()
        device.menu_items = []
        device.api.async_get_properties = AsyncMock(return_value=self.make_data())
        device.api.async_get_menu_items = AsyncMock(
            side_effect=[ConnectionException(500), [{"id": 1, PropertyType.VALUE: 3}]]
        )

        async def refresh_twice():
            await device.async_update_state()
            self.assertEqual(device.menu_items, [])
            self.assertEqual(device.data, self.make_data())
            await device.async_update_state()

        with self.assertLogs("ariston.galevo_device", level="WARNING"):
            asyncio.run(refresh_twice())

        self.assertEqual(device.menu_items, [{"id": 1, PropertyType.VALUE: 3}])

    def test_primary_properties_and_non_transient_menu_errors_still_raise(self):
        device = self.make_device()
        device.api.async_get_properties = AsyncMock(
            side_effect=ConnectionException(500)
        )
        device.api.async_get_menu_items = AsyncMock(return_value=device.menu_items)

        async def refresh_primary_failure():
            await device.async_update_state()

        with self.assertRaises(ConnectionException):
            asyncio.run(refresh_primary_failure())

        device.api.async_get_properties = AsyncMock(return_value=self.make_data())
        device.api.async_get_menu_items = AsyncMock(
            side_effect=ConnectionException(401)
        )

        async def refresh_menu_auth_failure():
            await device.async_update_state()

        with self.assertRaises(ConnectionException):
            asyncio.run(refresh_menu_auth_failure())

    def test_sync_menu_http_failure_preserves_previous_items(self):
        device = self.make_device()
        previous_menu_items = list(device.menu_items)
        fresh_data = self.make_data()
        fresh_data["items"][0][PropertyType.VALUE] = 42
        device.api.get_properties.return_value = fresh_data
        device.api.get_menu_items.side_effect = ConnectionException(500)

        with self.assertLogs("ariston.galevo_device", level="WARNING"):
            device.update_state()

        self.assertEqual(device.data, fresh_data)
        self.assertEqual(device.menu_items, previous_menu_items)

    def test_sync_non_transient_menu_errors_still_raise(self):
        device = self.make_device()
        device.api.get_properties.return_value = self.make_data()
        device.api.get_menu_items.side_effect = ConnectionException(401)

        with self.assertRaises(ConnectionException):
            device.update_state()

    def test_consumption_settings_and_energy_account_paths(self):
        device = self.make_device()
        device.consumptions_settings = {
            ConsumptionProperties.ELEC_COST: 0.25,
            ConsumptionProperties.GAS_COST: 0.1,
            ConsumptionProperties.GAS_TYPE: GasType.NATURAL_GAS.value,
            ConsumptionProperties.CURRENCY: Currency.EUR.value,
            ConsumptionProperties.GAS_ENERGY_UNIT: GasEnergyUnit.KWH.value,
        }
        self.assertEqual(device.elect_cost, 0.25)
        self.assertEqual(device.gas_cost, 0.1)
        self.assertEqual(device.gas_type, GasType.NATURAL_GAS.name)
        self.assertEqual(device.currency, Currency.EUR.name)
        self.assertEqual(device.gas_energy_unit, GasEnergyUnit.KWH.name)
        self.assertEqual(device.get_gas_types(), [item.name for item in GasType])
        self.assertEqual(device.get_currencies(), [item.name for item in Currency])
        self.assertEqual(device.get_gas_energy_units(), [item.name for item in GasEnergyUnit])
        device.consumptions_settings[ConsumptionProperties.GAS_TYPE] = 999
        device.consumptions_settings[ConsumptionProperties.CURRENCY] = 999
        device.consumptions_settings[ConsumptionProperties.GAS_ENERGY_UNIT] = 999
        self.assertIsNone(device.gas_type)
        self.assertIsNone(device.currency)
        self.assertIsNone(device.gas_energy_unit)

        device.set_gas_type("LPG")
        device.set_currency("USD")
        device.set_gas_energy_unit("THERM")
        device.set_elect_cost(0.3)
        device.set_gas_cost(0.2)
        self.assertEqual(device.consumptions_settings[ConsumptionProperties.ELEC_COST], 0.3)
        self.assertEqual(device.api.set_consumptions_settings.call_count, 5)
        device.api.async_set_consumptions_settings = AsyncMock()

        async def update_settings():
            await device.async_set_gas_type("PROPANE")
            await device.async_set_currency("EUR")
            await device.async_set_gas_energy_unit("MEGA_BTU")
            await device.async_set_elect_cost(0.4)
            await device.async_set_gas_cost(0.3)

        asyncio.run(update_settings())
        self.assertEqual(device.api.async_set_consumptions_settings.await_count, 5)
        self.assertEqual(device.consumptions_settings[ConsumptionProperties.GAS_COST], 0.3)

        device.energy_account = {"LastMonth": [{"gas": 3, "elect": 4, "cool": 5}, {"gas": 6, "elect": 7}]}
        self.assertEqual(device.gas_consumption_for_heating_last_month, 3)
        self.assertEqual(device.electricity_consumption_for_heating_last_month, 4)
        self.assertEqual(device.electricity_consumption_for_cooling_last_month, 5)
        self.assertEqual(device.gas_consumption_for_water_last_month, 6)
        self.assertEqual(device.electricity_consumption_for_water_last_month, 7)
        device.energy_account = {"LastMonth": [{"gas": 1, "elect": 2}]}
        self.assertIsNone(device.gas_consumption_for_water_last_month)
        self.assertIsNone(device.electricity_consumption_for_water_last_month)
        device.energy_account = {}
        self.assertIsNone(device.gas_consumption_for_heating_last_month)
        self.assertIsNone(device.electricity_consumption_for_heating_last_month)
        self.assertIsNone(device.electricity_consumption_for_cooling_last_month)

        sequences = [
            {"k": ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY.value, "p": ConsumptionTimeInterval.LAST_MONTH.value, "v": [1, 2]},
            {"k": ConsumptionType.CENTRAL_COOLING_TOTAL_ENERGY.value, "p": ConsumptionTimeInterval.LAST_MONTH.value, "v": [3, 4]},
            {"k": ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY.value, "p": ConsumptionTimeInterval.LAST_DAY.value, "v": [99]},
        ]
        device.consumptions_sequences = sequences
        self.assertEqual(device._calc_energy_account(), {"LastMonth": [{"elect": 3, "cool": 7}]})
        device.api.get_consumptions_sequences.return_value = sequences
        device.api.get_consumptions_settings.return_value = {"saved": True}
        device.api.get_energy_account.return_value = {}
        device.update_energy()
        self.assertEqual(device.energy_account, {"LastMonth": [{"elect": 3, "cool": 7}]})
        self.assertEqual(device.consumptions_settings, {"saved": True})

        device.api.async_get_consumptions_sequences = AsyncMock(return_value=sequences)
        device.api.async_get_consumptions_settings = AsyncMock(return_value={"async": True})
        device.api.async_get_energy_account = AsyncMock(return_value={"LastMonth": [{"gas": 1}]})
        asyncio.run(device.async_update_energy())
        self.assertEqual(device.energy_account, {"LastMonth": [{"gas": 1}]})
        self.assertEqual(device.consumptions_settings, {"async": True})
        device.api.async_get_energy_account.return_value = {"LastMonth": []}
        asyncio.run(device.async_update_energy())
        self.assertEqual(device.energy_account, {"LastMonth": [{"elect": 3, "cool": 7}]})

    def test_calculated_energy_account_sums_only_last_month_days(self):
        device = self.make_device()
        cases = [
            (date(2026, 12, 5), 30),  # 30 November days, then 1-4 December
            (date(2027, 3, 10), 28),  # 28 February days, then 1-9 March
            (date(2027, 1, 3), 31),  # 31 December days, then 1-2 January
            (date(2026, 12, 1), 30),  # 30 November days only
        ]
        for today, days_in_last_month in cases:
            elapsed_days_this_month = today.day - 1
            device.consumptions_sequences = [
                {
                    "k": ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY.value,
                    "p": ConsumptionTimeInterval.LAST_MONTH.value,
                    "v": [2] * days_in_last_month + [50] * elapsed_days_this_month,
                },
                {
                    "k": ConsumptionType.CENTRAL_COOLING_TOTAL_ENERGY.value,
                    "p": ConsumptionTimeInterval.LAST_MONTH.value,
                    "v": [1] * days_in_last_month + [50] * elapsed_days_this_month,
                },
            ]
            with (
                self.subTest(today=today),
                patch("ariston.galevo_device.date", wraps=date) as mock_date,
            ):
                mock_date.today.return_value = today
                self.assertEqual(
                    device._calc_energy_account(),
                    {"LastMonth": [{"elect": 2 * days_in_last_month, "cool": days_in_last_month}]},
                )

    def test_calculated_energy_account_prefers_last_month_from_monthly_sequence(self):
        device = self.make_device()
        heating, cooling = (
            ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY.value,
            ConsumptionType.CENTRAL_COOLING_TOTAL_ENERGY.value,
        )
        monthly = ConsumptionTimeInterval.LAST_YEAR.value
        daily = ConsumptionTimeInterval.LAST_MONTH.value
        device.consumptions_sequences = [
            # January of last year up to last month: 23 values in December.
            {"k": heating, "p": monthly, "v": [0.0] * 22 + [403.5]},
            {"k": cooling, "p": monthly, "v": [0.0] * 18 + [70.1, 115.5, 12.5, 0.0, 0.0]},
            {"k": heating, "p": daily, "v": [2] * 34},
            {"k": cooling, "p": daily, "v": [1] * 34},
        ]
        self.assertEqual(
            device._calc_energy_account(),
            {"LastMonth": [{"elect": 403.5, "cool": 0.0}]},
        )

        # Without a last monthly value, the daily sequence is used.
        device.consumptions_sequences[0]["v"][-1] = None
        device.consumptions_sequences[1]["v"] = []
        with patch("ariston.galevo_device.date", wraps=date) as mock_date:
            mock_date.today.return_value = date(2026, 12, 5)
            self.assertEqual(
                device._calc_energy_account(),
                {"LastMonth": [{"elect": 60, "cool": 30}]},
            )

            # A sequence whose values are null counts as missing.
            device.consumptions_sequences[0]["v"] = None
            device.consumptions_sequences[3]["v"] = None
            self.assertEqual(
                device._calc_energy_account(),
                {"LastMonth": [{"elect": 60, "cool": 0}]},
            )

    def test_calculated_energy_account_counts_last_month_in_the_plant_date(self):
        device = self.make_device()
        cases = [
            # Host still on 31 March while the plant is on 1 April: all of March.
            (date(2027, 3, 31), 31, 0, 31),
            # Host already on 1 April while the plant is on 31 March.
            (date(2027, 4, 1), 28, 30, 28),
            # A length that fits no neighbouring date: the host's date decides.
            (date(2026, 12, 5), 2, 0, 2),
        ]
        for today, last_month_days, this_month_days, expected in cases:
            device.consumptions_sequences = [
                {
                    "k": ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY.value,
                    "p": ConsumptionTimeInterval.LAST_MONTH.value,
                    "v": [1] * last_month_days + [50] * this_month_days,
                },
            ]
            with (
                self.subTest(today=today),
                patch("ariston.galevo_device.date", wraps=date) as mock_date,
            ):
                mock_date.today.return_value = today
                self.assertEqual(
                    device._calc_energy_account(),
                    {"LastMonth": [{"elect": expected, "cool": 0}]},
                )

    def test_heat_pump_menu_items_availability_getters_and_error_handling(self):
        device = self.make_device()
        device.features = {
            DeviceFeatures.HP_SYS: True,
            DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}],
        }
        hp_items = [
            {
                "id": MenuItemNames.SIGNAL_STRENGTH.value,
                PropertyType.VALUE: 80,
                PropertyType.UNIT: "%",
            },
            {
                "id": MenuItemNames.CH_RETURN_TEMP.value,
                PropertyType.VALUE: 3276.0,
                PropertyType.UNIT: "°C",
                "isEnum": False,
                PropertyType.MIN: -3277.0,
                PropertyType.MAX: 3276.0,
            },
            {
                "id": MenuItemNames.CH_BACKUP_RESISTANCE_1.value,
                PropertyType.VALUE: 0.0,
                "isEnum": True,
                PropertyType.MIN: 0.0,
                PropertyType.MAX: 1.0,
            },
            {
                "id": MenuItemNames.HP_MODE.value,
                PropertyType.VALUE: 9.0,
                "isEnum": True,
                PropertyType.OPTIONS: {
                    "0": "OFF",
                    "3": "Heating",
                    "9": "Defrost",
                    "17": "Defrost",
                },
            },
            {
                "id": MenuItemNames.HP_OUTSIDE_AIR_TEMP.value,
                PropertyType.VALUE: 0.0,
                PropertyType.UNIT: "°C",
                "isEnum": False,
                PropertyType.MIN: -3277.0,
                PropertyType.MAX: 3276.0,
            },
            {
                "id": MenuItemNames.HP_WATER_FLOW_TEMP.value,
                PropertyType.VALUE: 33.0,
                PropertyType.UNIT: "°C",
                "isEnum": False,
                PropertyType.MIN: -3277.0,
                PropertyType.MAX: 3276.0,
            },
            {
                "id": MenuItemNames.CH_FLOW_TEMP_SYSTEM.value,
                PropertyType.VALUE: -3276.8,
                PropertyType.UNIT: "°C",
                "isEnum": False,
                PropertyType.MIN: -3276.8,
                PropertyType.MAX: 3276.7,
            },
        ]
        data_without_ch_flow = self.make_data()
        data_without_ch_flow["items"] = [
            item
            for item in data_without_ch_flow["items"]
            if item["id"] != DeviceProperties.CH_FLOW_TEMP
        ]
        device.api.get_properties.return_value = data_without_ch_flow
        device.api.get_menu_items.return_value = hp_items

        device.update_state()

        device.api.get_menu_items.assert_called_once_with(
            "gw-1", include_hybrid_items=True
        )
        self.assertFalse(
            device.custom_features[str(MenuItemNames.CH_RETURN_TEMP.value)]
        )
        self.assertIsNone(device.ch_return_temp_value)
        self.assertTrue(
            device.custom_features[str(MenuItemNames.CH_BACKUP_RESISTANCE_1.value)]
        )
        self.assertTrue(device.custom_features[str(MenuItemNames.HP_MODE.value)])
        self.assertTrue(
            device.custom_features[str(MenuItemNames.HP_OUTSIDE_AIR_TEMP.value)]
        )
        self.assertTrue(
            device.custom_features[str(MenuItemNames.HP_WATER_FLOW_TEMP.value)]
        )
        self.assertFalse(device.custom_features[DeviceProperties.CH_FLOW_TEMP])

        self.assertIs(device.ch_backup_resistance_1_value, False)
        self.assertEqual(device.hp_mode_value, "Defrost")
        self.assertEqual(device.hp_mode_options, ["OFF", "Heating", "Defrost"])
        self.assertEqual(device.hp_outside_air_temp_value, 0.0)
        self.assertEqual(device.hp_outside_air_temp_unit, "°C")
        self.assertEqual(device.hp_water_flow_temp_value, 33.0)
        self.assertEqual(device.hp_water_flow_temp_unit, "°C")
        self.assertIsNone(device.ch_flow_temp_value)
        self.assertEqual(device.ch_flow_temp_unit, "°C")

        device.api.async_get_properties = AsyncMock(return_value=data_without_ch_flow)
        updated_hp = [
            {
                "id": MenuItemNames.CH_BACKUP_RESISTANCE_1.value,
                PropertyType.VALUE: 1.0,
                "isEnum": True,
            },
            {
                "id": MenuItemNames.HP_MODE.value,
                PropertyType.VALUE: 3.0,
                PropertyType.OPTIONS: None,
            },
            {
                "id": MenuItemNames.HP_OUTSIDE_AIR_TEMP.value,
                PropertyType.VALUE: None,
            },
            {
                "id": MenuItemNames.HP_WATER_FLOW_TEMP.value,
                PropertyType.VALUE: 25.0,
                "error": True,
            },
            {
                "id": MenuItemNames.CH_FLOW_TEMP_SYSTEM.value,
                PropertyType.VALUE: 31.0,
                PropertyType.UNIT: "°C",
            },
        ]
        device.api.async_get_menu_items = AsyncMock(return_value=updated_hp)
        asyncio.run(device.async_update_state())
        device.api.async_get_menu_items.assert_awaited_once_with(
            "gw-1", include_hybrid_items=True
        )
        self.assertIs(device.ch_backup_resistance_1_value, True)
        self.assertEqual(device.hp_mode_value, "3.0")
        self.assertEqual(device.hp_mode_options, [])
        self.assertFalse(
            device.custom_features[str(MenuItemNames.HP_OUTSIDE_AIR_TEMP.value)]
        )
        self.assertFalse(
            device.custom_features[str(MenuItemNames.HP_WATER_FLOW_TEMP.value)]
        )
        self.assertTrue(device.custom_features[DeviceProperties.CH_FLOW_TEMP])
        self.assertEqual(device.ch_flow_temp_value, 31.0)
        self.assertEqual(device.ch_flow_temp_unit, "°C")

        device.menu_items = [
            {
                "id": MenuItemNames.PUMP_MODULATION.value,
                PropertyType.VALUE: 100.0,
                PropertyType.UNIT: "%",
                "isEnum": False,
                PropertyType.MIN: 0.0,
                PropertyType.MAX: 100.0,
            },
            {
                "id": MenuItemNames.HP_OUTSIDE_AIR_TEMP.value,
                PropertyType.VALUE: -20.0,
                PropertyType.UNIT: "°C",
                "isEnum": False,
                PropertyType.MIN: -20.0,
                PropertyType.MAX: 50.0,
            },
            {"id": MenuItemNames.HP_MODE.value, PropertyType.VALUE: "Standby"},
        ]
        device._update_state()
        self.assertTrue(
            device.custom_features[str(MenuItemNames.PUMP_MODULATION.value)]
        )
        self.assertEqual(
            device.get_menu_item_value(MenuItemNames.PUMP_MODULATION.value), 100.0
        )
        self.assertTrue(
            device.custom_features[str(MenuItemNames.HP_OUTSIDE_AIR_TEMP.value)]
        )
        self.assertEqual(device.hp_outside_air_temp_value, -20.0)
        self.assertEqual(
            device.get_menu_item_value(MenuItemNames.HP_MODE.value), "Standby"
        )
        self.assertEqual(device.hp_mode_value, "Standby")
        device.menu_items = [
            {"id": MenuItemNames.HP_MODE.value, PropertyType.VALUE: None}
        ]
        self.assertIsNone(device.hp_mode_value)
        self.assertIsNone(device.ch_backup_resistance_1_value)
        device.menu_items = []
        self.assertIsNone(device.hp_mode_value)

    def test_zero_ch_return_temperature_is_unavailable_but_other_zero_values_are_valid(self):
        device = self.make_device()
        device.menu_items = [
            {
                "id": MenuItemNames.CH_RETURN_TEMP.value,
                PropertyType.VALUE: 0.0,
                PropertyType.UNIT: "°C",
            },
            {
                "id": MenuItemNames.HP_OUTSIDE_AIR_TEMP.value,
                PropertyType.VALUE: 0.0,
                PropertyType.UNIT: "°C",
            },
        ]

        self.assertIsNone(device.ch_return_temp_value)
        self.assertEqual(device.hp_outside_air_temp_value, 0.0)


if __name__ == "__main__":
    unittest.main()
