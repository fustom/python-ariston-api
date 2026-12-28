"""Galevo device class for Ariston module."""

from __future__ import annotations
import asyncio

import logging
import math
from datetime import date, timedelta
from typing import Any, Optional

from .ariston_api import AristonAPI, ConnectionException
from .const import (
    ConsumptionProperties,
    ConsumptionTimeInterval,
    ConsumptionType,
    Currency,
    CustomDeviceFeatures,
    DeviceFeatures,
    DeviceProperties,
    GasEnergyUnit,
    GasType,
    HOLIDAY_DATE_FORMAT,
    PlantMode,
    PropertyType,
    ThermostatProperties,
    ZoneAttribute,
    ZoneMode,
    MenuItemNames,
    Weather,
)
from .device import AristonDevice

_LOGGER = logging.getLogger(__name__)
_MENU_ITEM_UNAVAILABLE_VALUES = frozenset({3276.0, 3276.7, -3276.8, -3277.0})
_CH_RETURN_TEMP_UNAVAILABLE_VALUES = _MENU_ITEM_UNAVAILABLE_VALUES | {0.0}


def _days_in_previous_month(day: date) -> int:
    """Return the number of days in the month before the one holding day."""
    return (day.replace(day=1) - timedelta(days=1)).day


def _last_month_days(length: int) -> int:
    """Return how many values of a LAST_MONTH sequence belong to last month.

    The sequence holds one value per day from the 1st of last month up to
    yesterday, in the plant's time zone. Near midnight the plant's date can
    differ from the host's by a day, so use the neighbouring date whose
    layout matches the sequence's length; the lengths of three consecutive
    days always differ.
    """
    today = date.today()
    for offset in (0, 1, -1):
        day = today + timedelta(days=offset)
        days_in_last_month = _days_in_previous_month(day)
        if length == days_in_last_month + day.day - 1:
            return days_in_last_month
    return _days_in_previous_month(today)


class AristonGalevoDevice(AristonDevice):
    """Class representing a physical device, it's state and properties."""

    def __init__(
        self,
        api: AristonAPI,
        attributes: dict[str, Any],
        is_metric: bool = True,
        language_tag: str = "en-US",
    ) -> None:
        super().__init__(api, attributes)
        self.umsys = "si" if is_metric else "us"
        self.language_tag = language_tag
        self.consumptions_settings: dict[str, Any] = {}
        self.energy_account: dict[str, Any] = {}
        self.menu_items: list[dict[str, Any]] = []

    @property
    def consumption_type(self) -> str:
        """String to get consumption type"""
        return f"Ch{'%2CDhw' if self.has_dhw else ''}{'%2CCooling' if self.hpmp_sys else ''}"

    @property
    def plant_mode_supported(self) -> bool:
        """Returns whether plant mode is supported"""
        return True

    def _update_state(self) -> None:
        """Set custom features"""
        if self.custom_features.get(CustomDeviceFeatures.HAS_OUTSIDE_TEMP) is None:
            temp = self._get_item_by_id(
                DeviceProperties.OUTSIDE_TEMP, PropertyType.VALUE
            )
            max_temp = self._get_item_by_id(
                DeviceProperties.OUTSIDE_TEMP, PropertyType.MAX
            )
            self.custom_features[CustomDeviceFeatures.HAS_OUTSIDE_TEMP] = (
                temp != max_temp
            )

        if self.custom_features.get(DeviceProperties.DHW_STORAGE_TEMPERATURE) is None:
            storage_temp = self._get_item_by_id(
                DeviceProperties.DHW_STORAGE_TEMPERATURE, PropertyType.VALUE
            )
            max_storage_temp = self._get_item_by_id(
                DeviceProperties.DHW_STORAGE_TEMPERATURE, PropertyType.MAX
            )
            self.custom_features[DeviceProperties.DHW_STORAGE_TEMPERATURE] = (
                storage_temp is not None and storage_temp != max_storage_temp
            )

        self.custom_features[DeviceProperties.CH_FLOW_TEMP] = (
            self.ch_flow_temp_value is not None
        )
        for menu_item in (
            MenuItemNames.CH_RETURN_TEMP,
            MenuItemNames.CH_FLOW_TEMP_BOILER,
            MenuItemNames.GAS_POWER,
            MenuItemNames.DHW_FLOW_RATE,
            MenuItemNames.PUMP_MODULATION,
            MenuItemNames.CH_BACKUP_RESISTANCE_1,
            MenuItemNames.HP_MODE,
            MenuItemNames.HP_OUTSIDE_AIR_TEMP,
            MenuItemNames.HP_WATER_FLOW_TEMP,
        ):
            self.custom_features[str(menu_item.value)] = (
                self.get_menu_item_value(menu_item.value) is not None
            )
        for item_id in (
            DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP,
            DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP,
        ):
            self.custom_features[item_id] = (
                self._get_dhw_program_temperature(item_id) is not None
                and self._get_item_by_id(item_id, PropertyType.UNIT) in ("°C", "°F")
            )
        self.custom_features[DeviceProperties.IS_QUIET] = (
            self.is_quiet_value is not None
        )

    def _should_include_hybrid_menu_items(self) -> bool:
        """Return True if the device is a hybrid or heat pump system."""
        return bool(
            self.features.get(DeviceFeatures.HYBRID_SYS) is True
            or self.features.get(DeviceFeatures.HP_SYS) is True
        )

    def update_state(self) -> None:
        """Update the device states from the cloud"""
        if len(self.features) == 0:
            self.get_features()

        self.data = self.api.get_properties(
            self.gw,
            self.features,
            self.language_tag,
            self.umsys,
        )
        try:
            self.menu_items = self.api.get_menu_items(
                self.gw,
                include_hybrid_items=self._should_include_hybrid_menu_items(),
            )
        except ConnectionException as error:
            if not self._should_retain_menu_items_after_error(error):
                raise
        self._update_state()

    async def async_update_state(self) -> None:
        """Async update the device states from the cloud"""
        if len(self.features) == 0:
            await self.async_get_features()

        (self.data, self.menu_items) = await asyncio.gather(
            self.api.async_get_properties(
                self.gw,
                self.features,
                self.language_tag,
                self.umsys,
            ),
            self._async_get_menu_items(
                include_hybrid_items=self._should_include_hybrid_menu_items()
            ),
        )
        self._update_state()

    async def _async_get_menu_items(
        self, include_hybrid_items: bool = False
    ) -> list[dict[str, Any]]:
        """Get menu items while retaining the last values for server errors."""
        try:
            return await self.api.async_get_menu_items(
                self.gw, include_hybrid_items=include_hybrid_items
            )
        except ConnectionException as error:
            if not self._should_retain_menu_items_after_error(error):
                raise
            return self.menu_items

    def _should_retain_menu_items_after_error(
        self, error: ConnectionException
    ) -> bool:
        """Log and identify menu server errors that can use cached values."""
        status = error.args[0] if error.args else None
        if status not in (500, 550):
            return False

        _LOGGER.warning(
            "Could not fetch menu items for gateway %s (HTTP %s); "
            "retaining the last successful values",
            self.gw,
            status,
        )
        return True

    def _get_features(self) -> None:
        """Set custom features"""
        self.custom_features[CustomDeviceFeatures.HAS_DHW] = (
            self.features.get(DeviceFeatures.HAS_BOILER, False)
            or self.features.get(DeviceFeatures.DHW_BOILER_PRESENT, False)
            or self.features.get(DeviceFeatures.DHW_MODE_CHANGEABLE, False)
            or self.features.get(DeviceFeatures.DHW_PROG_SUPPORTED, False)
        )

    def get_features(self) -> None:
        """Get device features wrapper"""
        super().get_features()
        self._get_features()

    async def async_get_features(self) -> None:
        """Async get device features wrapper"""
        await super().async_get_features()
        self._get_features()

    @property
    def zones(self) -> list[dict[str, Any]]:
        """Get device zones wrapper"""
        return self.features.get(DeviceFeatures.ZONES, list[dict[str, Any]])

    @property
    def zone_numbers(self) -> list[int]:
        """Get the numbers of the visible zones."""
        return [
            zone.get(ZoneAttribute.NUM, 0)
            for zone in self.zones
            if not zone.get(ZoneAttribute.IS_HIDDEN, False)
        ]

    @property
    def water_heater_current_temperature(self) -> Optional[float]:
        """Get water heater current temperature"""
        if self.custom_features.get(DeviceProperties.DHW_STORAGE_TEMPERATURE):
            return self._get_item_by_id(
                DeviceProperties.DHW_STORAGE_TEMPERATURE, PropertyType.VALUE
            )
        return self._get_item_by_id(DeviceProperties.DHW_TEMP, PropertyType.VALUE)

    @property
    def water_heater_minimum_temperature(self) -> float:
        """Get water heater minimum temperature"""
        return self._get_item_by_id(DeviceProperties.DHW_TEMP, PropertyType.MIN)

    @property
    def water_heater_maximum_temperature(self) -> Optional[float]:
        """Get water heater maximum temperature"""
        return self._get_item_by_id(DeviceProperties.DHW_TEMP, PropertyType.MAX)

    @property
    def water_heater_target_temperature(self) -> Optional[float]:
        """Get water heater target temperature"""
        return self._get_item_by_id(DeviceProperties.DHW_TEMP, PropertyType.VALUE)

    def _get_dhw_program_temperature(self, item_id: DeviceProperties) -> Optional[float]:
        """Return a valid DHW program temperature, including zero."""
        value = self._get_item_by_id(item_id, PropertyType.VALUE)
        if isinstance(value, bool):
            return None
        try:
            temperature = float(value)
        except (TypeError, ValueError):
            return None
        return temperature if math.isfinite(temperature) else None

    @property
    def dhw_program_comfort_temp_value(self) -> Optional[float]:
        """Get the DHW time program comfort temperature."""
        return self._get_dhw_program_temperature(
            DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP
        )

    @property
    def dhw_program_comfort_temp_unit(self) -> Optional[str]:
        """Get the DHW time program comfort temperature unit."""
        return self._get_item_by_id(
            DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, PropertyType.UNIT
        )

    @property
    def dhw_program_economy_temp_value(self) -> Optional[float]:
        """Get the DHW time program economy temperature."""
        return self._get_dhw_program_temperature(
            DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP
        )

    @property
    def dhw_program_economy_temp_unit(self) -> Optional[str]:
        """Get the DHW time program economy temperature unit."""
        return self._get_item_by_id(
            DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP, PropertyType.UNIT
        )

    @property
    def dhw_program_comfort_temp_min(self) -> Optional[float]:
        """Get the DHW time program comfort temperature minimum."""
        return self._get_item_by_id(
            DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, PropertyType.MIN
        )

    @property
    def dhw_program_comfort_temp_max(self) -> Optional[float]:
        """Get the DHW time program comfort temperature maximum."""
        return self._get_item_by_id(
            DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, PropertyType.MAX
        )

    @property
    def dhw_program_economy_temp_min(self) -> Optional[float]:
        """Get the DHW time program economy temperature minimum."""
        return self._get_item_by_id(
            DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP, PropertyType.MIN
        )

    @property
    def dhw_program_economy_temp_max(self) -> Optional[float]:
        """Get the DHW time program economy temperature maximum."""
        return self._get_item_by_id(
            DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP, PropertyType.MAX
        )

    def set_dhw_program_comfort_temp(self, temperature: float) -> None:
        """Set the DHW time program comfort temperature."""
        self.set_item_by_id(DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, temperature)

    async def async_set_dhw_program_comfort_temp(self, temperature: float) -> None:
        """Async set the DHW time program comfort temperature."""
        await self.async_set_item_by_id(
            DeviceProperties.DHW_TIMEPROG_COMFORT_TEMP, temperature
        )

    def set_dhw_program_economy_temp(self, temperature: float) -> None:
        """Set the DHW time program economy temperature."""
        self.set_item_by_id(DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP, temperature)

    async def async_set_dhw_program_economy_temp(self, temperature: float) -> None:
        """Async set the DHW time program economy temperature."""
        await self.async_set_item_by_id(
            DeviceProperties.DHW_TIMEPROG_ECONOMY_TEMP, temperature
        )

    @property
    def buffer_program_comfort_heating_temp_value(self) -> Optional[float]:
        """Get the buffer time program comfort heating temperature."""
        return self._get_dhw_program_temperature(
            DeviceProperties.BUFFER_TIME_PROG_COMFORT_HEATING_TEMP
        )

    @property
    def buffer_program_comfort_heating_temp_min(self) -> Optional[float]:
        """Get the buffer time program comfort heating temperature minimum."""
        return self._get_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_COMFORT_HEATING_TEMP, PropertyType.MIN
        )

    @property
    def buffer_program_comfort_heating_temp_max(self) -> Optional[float]:
        """Get the buffer time program comfort heating temperature maximum."""
        return self._get_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_COMFORT_HEATING_TEMP, PropertyType.MAX
        )

    @property
    def buffer_program_economy_heating_temp_value(self) -> Optional[float]:
        """Get the buffer time program economy heating temperature."""
        return self._get_dhw_program_temperature(
            DeviceProperties.BUFFER_TIME_PROG_ECONOMY_HEATING_TEMP
        )

    @property
    def buffer_program_economy_heating_temp_min(self) -> Optional[float]:
        """Get the buffer time program economy heating temperature minimum."""
        return self._get_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_ECONOMY_HEATING_TEMP, PropertyType.MIN
        )

    @property
    def buffer_program_economy_heating_temp_max(self) -> Optional[float]:
        """Get the buffer time program economy heating temperature maximum."""
        return self._get_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_ECONOMY_HEATING_TEMP, PropertyType.MAX
        )

    def set_buffer_program_comfort_heating_temp(self, temperature: float) -> None:
        """Set the buffer time program comfort heating temperature."""
        self.set_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_COMFORT_HEATING_TEMP, temperature
        )

    async def async_set_buffer_program_comfort_heating_temp(
        self, temperature: float
    ) -> None:
        """Async set the buffer time program comfort heating temperature."""
        await self.async_set_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_COMFORT_HEATING_TEMP, temperature
        )

    def set_buffer_program_economy_heating_temp(self, temperature: float) -> None:
        """Set the buffer time program economy heating temperature."""
        self.set_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_ECONOMY_HEATING_TEMP, temperature
        )

    async def async_set_buffer_program_economy_heating_temp(
        self, temperature: float
    ) -> None:
        """Async set the buffer time program economy heating temperature."""
        await self.async_set_item_by_id(
            DeviceProperties.BUFFER_TIME_PROG_ECONOMY_HEATING_TEMP, temperature
        )

    @property
    def water_heater_temperature_decimals(self) -> int:
        """Get water heater temperature decimals"""
        return self._get_item_by_id(DeviceProperties.DHW_TEMP, PropertyType.DECIMALS)

    @property
    def water_heater_temperature_unit(self) -> str:
        """Get water heater temperature unit"""
        return self._get_item_by_id(DeviceProperties.DHW_TEMP, PropertyType.UNIT)

    @property
    def water_heater_temperature_step(self) -> int:
        """Get water heater temperature step"""
        return self._get_item_by_id(DeviceProperties.DHW_TEMP, PropertyType.STEP)

    @property
    def water_heater_mode_operation_texts(self) -> list[str]:
        """Get water heater operation mode texts"""
        return self._get_item_by_id(DeviceProperties.DHW_MODE, PropertyType.OPT_TEXTS)

    @property
    def water_heater_mode_options(self) -> list[int]:
        """Get water heater operation options"""
        return self._get_item_by_id(DeviceProperties.DHW_MODE, PropertyType.OPTIONS)

    @property
    def water_heater_mode_value(self) -> Optional[int]:
        """Get water heater mode value"""
        return self._get_item_by_id(DeviceProperties.DHW_MODE, PropertyType.VALUE)

    def get_zone_heat_request_value(self, zone_number: int) -> str:
        """Get zone heat request value"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_HEAT_REQUEST, PropertyType.VALUE, zone_number
        )

    def get_zone_economy_temp_value(self, zone_number: int) -> str:
        """Get zone economy temperature value"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_ECONOMY_TEMP, PropertyType.VALUE, zone_number
        )

    @property
    def is_plant_in_heat_mode(self) -> bool:
        """Is the plant in a heat mode"""
        return self.plant_mode in [
            PlantMode.WINTER,
            PlantMode.HEATING_ONLY,
        ]

    @property
    def is_plant_in_cool_mode(self) -> bool:
        """Is the plant in a cool mode"""
        return self.plant_mode in [
            PlantMode.COOLING,
            PlantMode.COOLING_ONLY,
        ]

    def is_zone_in_manual_mode(self, zone: int) -> bool:
        """Is zone in manual mode"""
        return self.get_zone_mode(zone) in [
            ZoneMode.MANUAL,
            ZoneMode.MANUAL_NIGHT,
        ]

    def is_zone_in_time_program_mode(self, zone: int) -> bool:
        """Is zone in time program mode"""
        return self.get_zone_mode(zone) in [
            ZoneMode.TIME_PROGRAM,
        ]

    def is_zone_mode_options_contains_manual(self, zone: int) -> bool:
        """Is zone mode options contains manual mode"""
        return ZoneMode.MANUAL.value in self.get_zone_mode_options(
            zone
        ) or ZoneMode.MANUAL_NIGHT.value in self.get_zone_mode_options(zone)

    def is_zone_mode_options_contains_time_program(self, zone: int) -> bool:
        """Is zone mode options contains time program mode"""
        return ZoneMode.TIME_PROGRAM.value in self.get_zone_mode_options(zone)

    def is_zone_mode_options_contains_off(self, zone: int) -> bool:
        """Is zone mode options contains off mode"""
        return ZoneMode.OFF.value in self.get_zone_mode_options(zone)

    @property
    def is_plant_mode_options_contains_off(self) -> bool:
        """Is plant mode options contains off mode"""
        return PlantMode.OFF.value in self.plant_mode_options

    @property
    def is_plant_mode_options_contains_cooling(self) -> bool:
        """Is plant mode options contains cooling mode"""
        return (
            PlantMode.COOLING.value in self.plant_mode_options
            or PlantMode.COOLING_ONLY.value in self.plant_mode_options
        )

    @property
    def holiday_expires_on(self) -> str:
        """Get holiday expires on"""
        return self._get_item_by_id(DeviceProperties.HOLIDAY, PropertyType.EXPIRES_ON)

    @property
    def automatic_thermoregulation(self) -> str:
        """Get automatic thermoregulation"""
        return self._get_item_by_id(
            DeviceProperties.AUTOMATIC_THERMOREGULATION, PropertyType.VALUE
        )

    @property
    def heating_circuit_pressure_value(self) -> str:
        """Get heating circuit pressure value"""
        return self._get_item_by_id(
            DeviceProperties.HEATING_CIRCUIT_PRESSURE, PropertyType.VALUE
        )

    @property
    def heating_circuit_pressure_unit(self) -> str:
        """Get heating circuit pressure unit"""
        return self._get_item_by_id(
            DeviceProperties.HEATING_CIRCUIT_PRESSURE, PropertyType.UNIT
        )

    @property
    def hybrid_mode(self) -> str:
        """Get hybrid mode value"""
        return self.hybrid_mode_opt_texts[
            self.hybrid_mode_options.index(self.hybrid_mode_value)
        ]

    @property
    def hybrid_mode_value(self) -> str:
        """Get hybrid mode value"""
        return self._get_item_by_id(DeviceProperties.HYBRID_MODE, PropertyType.VALUE)

    @property
    def hybrid_mode_options(self) -> str:
        """Get hybrid mode options"""
        return self._get_item_by_id(DeviceProperties.HYBRID_MODE, PropertyType.OPTIONS)

    @property
    def hybrid_mode_opt_texts(self) -> str:
        """Get hybrid mode opt texts"""
        return self._get_item_by_id(
            DeviceProperties.HYBRID_MODE, PropertyType.OPT_TEXTS
        )

    @property
    def buffer_control_mode(self) -> str:
        """Get buffer control mode"""
        return self.buffer_control_mode_opt_texts[
            self.buffer_control_mode_options.index(self.buffer_control_mode_value)
        ]

    @property
    def buffer_control_mode_value(self) -> str:
        """Get buffer control mode value"""
        return self._get_item_by_id(
            DeviceProperties.BUFFER_CONTROL_MODE, PropertyType.VALUE
        )

    @property
    def buffer_control_mode_options(self) -> str:
        """Get buffer control mode options"""
        return self._get_item_by_id(
            DeviceProperties.BUFFER_CONTROL_MODE, PropertyType.OPTIONS
        )

    @property
    def buffer_control_mode_opt_texts(self) -> str:
        """Get buffer control mode opt texts"""
        return self._get_item_by_id(
            DeviceProperties.BUFFER_CONTROL_MODE, PropertyType.OPT_TEXTS
        )

    @property
    def is_quiet_value(self) -> Optional[str]:
        """Get is quiet value"""
        return self._get_item_by_id(DeviceProperties.IS_QUIET, PropertyType.VALUE)

    @property
    def ch_flow_setpoint_temp_value(self) -> str:
        """Get central heating flow setpoint temperature value"""
        return self._get_item_by_id(
            DeviceProperties.CH_FLOW_SETPOINT_TEMP, PropertyType.VALUE
        )

    @property
    def ch_flow_temp_value(self) -> Optional[str]:
        """Get central heating flow temperature value"""
        value = self._get_item_by_id(
            DeviceProperties.CH_FLOW_TEMP, PropertyType.VALUE
        )
        if value is not None:
            return value
        return self.get_menu_item_value(MenuItemNames.CH_FLOW_TEMP_SYSTEM.value)

    @property
    def outside_temp_value(self) -> str:
        """Get outside temperature value"""
        return self._get_item_by_id(DeviceProperties.OUTSIDE_TEMP, PropertyType.VALUE)

    @property
    def outside_temp_unit(self) -> str:
        """Get outside temperature unit"""
        return self._get_item_by_id(DeviceProperties.OUTSIDE_TEMP, PropertyType.UNIT)

    @property
    def ch_flow_setpoint_temp_unit(self) -> str:
        """Get central heating flow setpoint temperature unit"""
        return self._get_item_by_id(
            DeviceProperties.CH_FLOW_SETPOINT_TEMP, PropertyType.UNIT
        )

    @property
    def ch_flow_temp_unit(self) -> str:
        """Get central heating flow temperature unit"""
        unit = self._get_item_by_id(
            DeviceProperties.CH_FLOW_TEMP, PropertyType.UNIT
        )
        if unit is not None:
            return unit
        return self._get_menu_item_by_id(
            MenuItemNames.CH_FLOW_TEMP_SYSTEM.value, PropertyType.UNIT
        )

    @property
    def is_flame_on_value(self) -> bool:
        """Get is flame on value"""
        return self._get_item_by_id(DeviceProperties.IS_FLAME_ON, PropertyType.VALUE)

    @property
    def is_heating_pump_on_value(self) -> bool:
        """Get is heating pump on value"""
        return self._get_item_by_id(
            DeviceProperties.IS_HEATING_PUMP_ON, PropertyType.VALUE
        )

    @property
    def is_resistor_on_value(self) -> bool:
        """Get is resistor on value: the electric heater of the DHW tank."""
        return self._get_item_by_id(DeviceProperties.IS_RESISTOR_ON, PropertyType.VALUE)

    @property
    def is_dhw_boost_on_value(self) -> bool:
        """Get is DHW boost on value"""
        return self._get_item_by_id(DeviceProperties.IS_DHW_BOOST, PropertyType.VALUE)

    def set_dhw_boost(self, boost_on: bool) -> None:
        """Set DHW boost on or off"""
        self.set_item_by_id(DeviceProperties.IS_DHW_BOOST, 1.0 if boost_on else 0.0)

    async def async_set_dhw_boost(self, boost_on: bool) -> None:
        """Async set DHW boost on or off"""
        await self.async_set_item_by_id(
            DeviceProperties.IS_DHW_BOOST, 1.0 if boost_on else 0.0
        )

    @property
    def weather_value(self) -> Optional[str]:
        """Get the weather condition name, or None for an unknown code."""
        value = self._get_item_by_id(DeviceProperties.WEATHER, PropertyType.VALUE)
        try:
            return Weather(int(value)).name
        except (TypeError, ValueError):
            return None

    @property
    def holiday_mode_value(self) -> bool:
        """Get holiday mode on value"""
        return self._get_item_by_id(DeviceProperties.HOLIDAY, PropertyType.VALUE)

    def get_zone_mode(self, zone: int) -> ZoneMode:
        """Get zone mode on value"""
        return ZoneMode(
            self._get_item_by_id(
                ThermostatProperties.ZONE_MODE,
                PropertyType.VALUE,
                zone,
                ZoneMode.UNDEFINED,
            )
        )

    def get_zone_mode_options(self, zone: int) -> list[int]:
        """Get zone mode on options"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_MODE, PropertyType.OPTIONS, zone
        )

    @property
    def plant_mode(self) -> PlantMode:
        """Get plant mode value"""
        return PlantMode(
            self._get_item_by_id(
                DeviceProperties.PLANT_MODE,
                PropertyType.VALUE,
                default=PlantMode.UNDEFINED,
            )
        )

    @property
    def plant_mode_options(self) -> list[int]:
        """Get plant mode on options"""
        return self._get_item_by_id(DeviceProperties.PLANT_MODE, PropertyType.OPTIONS)

    @property
    def plant_mode_opt_texts(self) -> list[str]:
        """Get plant mode on option texts"""
        return self._get_item_by_id(DeviceProperties.PLANT_MODE, PropertyType.OPT_TEXTS)

    @property
    def plant_mode_text(self) -> str:
        """Get plant mode on option texts"""
        current_plant_mode = self.plant_mode.value
        plant_mode_options = self.plant_mode_options
        if current_plant_mode in plant_mode_options:
            index = plant_mode_options.index(current_plant_mode)
            return self._get_item_by_id(
                DeviceProperties.PLANT_MODE, PropertyType.OPT_TEXTS
            )[index]
        return PlantMode.UNDEFINED.name

    @property
    def signal_strength_value(self) -> Any:
        """Get signal strength value"""
        return self.get_menu_item_value(MenuItemNames.SIGNAL_STRENGTH.value)

    @property
    def signal_strength_unit(self) -> Any:
        """Get signal strength unit"""
        return self.get_menu_item_unit(MenuItemNames.SIGNAL_STRENGTH.value)

    @property
    def ch_return_temp_value(self) -> Any:
        """Get ch return temp value"""
        return self.get_menu_item_value(MenuItemNames.CH_RETURN_TEMP.value)

    @property
    def ch_return_temp_unit(self) -> Any:
        """Get ch return temp unit"""
        return self.get_menu_item_unit(MenuItemNames.CH_RETURN_TEMP.value)

    @property
    def ch_backup_resistance_1_value(self) -> Optional[bool]:
        """Get CH backup resistance 1 state"""
        value = self.get_menu_item_value(MenuItemNames.CH_BACKUP_RESISTANCE_1.value)
        return bool(value) if value is not None else None

    @property
    def hp_mode_value(self) -> Optional[str]:
        """Get heat pump mode text"""
        value = self.get_menu_item_value(MenuItemNames.HP_MODE.value)
        if value is None:
            return None
        options = (
            self._get_menu_item_by_id(
                MenuItemNames.HP_MODE.value, PropertyType.OPTIONS
            )
            or {}
        )
        try:
            option_key = str(int(value))
        except (TypeError, ValueError):
            option_key = str(value)
        return options.get(option_key, str(value))

    @property
    def hp_mode_options(self) -> list[str]:
        """Get unique heat pump mode texts"""
        options = self._get_menu_item_by_id(
            MenuItemNames.HP_MODE.value, PropertyType.OPTIONS
        )
        if isinstance(options, dict):
            return list(dict.fromkeys(options.values()))
        return []

    @property
    def hp_outside_air_temp_value(self) -> Any:
        """Get heat pump outside air temp value"""
        return self.get_menu_item_value(MenuItemNames.HP_OUTSIDE_AIR_TEMP.value)

    @property
    def hp_outside_air_temp_unit(self) -> Any:
        """Get heat pump outside air temp unit"""
        return self.get_menu_item_unit(MenuItemNames.HP_OUTSIDE_AIR_TEMP.value)

    @property
    def hp_water_flow_temp_value(self) -> Any:
        """Get heat pump water flow temp value"""
        return self.get_menu_item_value(MenuItemNames.HP_WATER_FLOW_TEMP.value)

    @property
    def hp_water_flow_temp_unit(self) -> Any:
        """Get heat pump water flow temp unit"""
        return self.get_menu_item_unit(MenuItemNames.HP_WATER_FLOW_TEMP.value)

    def get_menu_item_value(self, menu_item_id: int) -> Any:
        """Return a value, treating the gateway's unavailable marker as empty."""
        return self._get_menu_item_by_id(menu_item_id, PropertyType.VALUE)

    def get_menu_item_unit(self, menu_item_id: int) -> Any:
        """Return a menu item's reported unit."""
        return self._get_menu_item_by_id(menu_item_id, PropertyType.UNIT)

    def get_measured_temp_unit(self, zone: int) -> str:
        """Get zone measured temp unit"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_MEASURED_TEMP, PropertyType.UNIT, zone
        )

    def get_measured_temp_decimals(self, zone: int) -> int:
        """Get zone measured temp decimals"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_MEASURED_TEMP, PropertyType.DECIMALS, zone
        )

    def get_measured_temp_value(self, zone: int) -> int:
        """Get zone measured temp value"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_MEASURED_TEMP, PropertyType.VALUE, zone
        )

    def get_comfort_temp_min(self, zone: int) -> int:
        """Get zone comfort temp min"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_COMFORT_TEMP, PropertyType.MIN, zone
        )

    def get_comfort_temp_max(self, zone: int) -> int:
        """Get zone comfort temp max"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_COMFORT_TEMP, PropertyType.MAX, zone
        )

    def get_comfort_temp_step(self, zone: int) -> int:
        """Get zone comfort temp step"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_COMFORT_TEMP, PropertyType.STEP, zone
        )

    def get_comfort_temp_value(self, zone: int) -> int:
        """Get zone comfort temp value"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_COMFORT_TEMP, PropertyType.VALUE, zone
        )

    def get_target_temp_step(self, zone: int) -> int:
        """Get zone target temp step"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_DESIRED_TEMP, PropertyType.STEP, zone
        )

    def get_target_temp_value(self, zone: int) -> int:
        """Get zone target temp value"""
        return self._get_item_by_id(
            ThermostatProperties.ZONE_DESIRED_TEMP, PropertyType.VALUE, zone
        )

    def get_heating_flow_offset_value(self, zone: int) -> int:
        """Get zone heating flow offset value"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_OFFSET, PropertyType.VALUE, zone
        )

    def get_heating_flow_offset_unit(self, zone: int) -> int:
        """Get zone heating flow offset unit"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_OFFSET, PropertyType.UNIT, zone
        )

    def get_heating_flow_offset_step(self, zone: int) -> int:
        """Get zone heating flow offset step"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_OFFSET, PropertyType.STEP, zone
        )

    def get_heating_flow_offset_max(self, zone: int) -> int:
        """Get zone heating flow offset max"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_OFFSET, PropertyType.MAX, zone
        )

    def get_heating_flow_offset_min(self, zone: int) -> int:
        """Get zone heating flow offset min"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_OFFSET, PropertyType.MIN, zone
        )

    def get_heating_flow_offset_decimals(self, zone: int) -> int:
        """Get zone heating flow offset decimals"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_OFFSET, PropertyType.DECIMALS, zone
        )

    def get_heating_flow_temp_value(self, zone: int) -> int:
        """Get zone heating flow temp value"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_TEMP, PropertyType.VALUE, zone
        )

    def get_heating_flow_temp_unit(self, zone: int) -> int:
        """Get zone heating flow temp unit"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_TEMP, PropertyType.UNIT, zone
        )

    def get_heating_flow_temp_step(self, zone: int) -> int:
        """Get zone heating flow temp step"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_TEMP, PropertyType.STEP, zone
        )

    def get_heating_flow_temp_max(self, zone: int) -> int:
        """Get zone heating flow temp max"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_TEMP, PropertyType.MAX, zone
        )

    def get_heating_flow_temp_min(self, zone: int) -> int:
        """Get zone heating flow temp min"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_TEMP, PropertyType.MIN, zone
        )

    def get_heating_flow_temp_decimals(self, zone: int) -> int:
        """Get zone heating flow temp decimals"""
        return self._get_item_by_id(
            ThermostatProperties.HEATING_FLOW_TEMP, PropertyType.DECIMALS, zone
        )

    def _get_item_by_id(
        self, item_id: str, item_value: str, zone_number: int = 0, default: Any = None
    ) -> Any:
        """Get item attribute from data"""
        return next(
            (
                item.get(item_value)
                for item in self.data.get("items", [])
                if item.get("id") == item_id
                and item.get(PropertyType.ZONE) == zone_number
            ),
            default,
        )

    def _get_option_value(self, item_id: str, option_text: str) -> int:
        """Get the option value that belongs to an option text"""
        opt_texts = self._get_item_by_id(item_id, PropertyType.OPT_TEXTS)
        options = self._get_item_by_id(item_id, PropertyType.OPTIONS)
        return options[opt_texts.index(option_text)]

    def _get_menu_item(self, menu_item_id: int) -> Optional[dict[str, Any]]:
        """Get raw menu item dict by ID"""
        return next(
            (
                item
                for item in self.menu_items
                if item.get("id") == menu_item_id
            ),
            None,
        )

    @staticmethod
    def _is_menu_item_available(item: Optional[dict[str, Any]]) -> bool:
        """Return True if a menu item returned a valid non-sentinel value"""
        if not item or item.get("error"):
            return False
        value = item.get(PropertyType.VALUE)
        if value is None:
            return False
        try:
            numeric_value = float(value)
            unavailable_values = _MENU_ITEM_UNAVAILABLE_VALUES
            if item.get("id") == MenuItemNames.CH_RETURN_TEMP.value:
                unavailable_values = _CH_RETURN_TEMP_UNAVAILABLE_VALUES
            if numeric_value in unavailable_values:
                return False
        except (TypeError, ValueError):
            pass
        return True

    def _get_menu_item_by_id(self, menu_item_id: int, item_value: str) -> Any:
        """Get item attribute from data"""
        item = self._get_menu_item(menu_item_id)
        if not item:
            return None
        if item_value == PropertyType.VALUE and not self._is_menu_item_available(item):
            return None
        return item.get(item_value)

    @property
    def elect_cost(self) -> Optional[float]:
        """Get electric consumption cost"""
        return self.consumptions_settings.get(ConsumptionProperties.ELEC_COST, None)

    @property
    def gas_cost(self) -> Optional[float]:
        """Get gas consumption cost"""
        return self.consumptions_settings.get(ConsumptionProperties.GAS_COST, None)

    @property
    def gas_type(self) -> Optional[str]:
        """Get gas type"""
        gas_type = self.consumptions_settings.get(ConsumptionProperties.GAS_TYPE, None)
        if gas_type in list(GasType):
            return GasType(gas_type).name
        return None

    @staticmethod
    def get_gas_types() -> list[str]:
        """Get all gas types"""
        return [c.name for c in GasType]

    def set_gas_type(self, selected: str):
        """Set gas type"""
        self._set_consumptions_settings(
            ConsumptionProperties.GAS_TYPE, GasType[selected].value
        )

    async def async_set_gas_type(self, selected: str):
        """Async set gas type"""
        await self._async_set_consumptions_settings(
            ConsumptionProperties.GAS_TYPE, GasType[selected].value
        )

    @property
    def currency(self) -> Optional[str]:
        """Get gas type"""
        currency = self.consumptions_settings.get(ConsumptionProperties.CURRENCY, None)
        if currency in list(Currency):
            return Currency(currency).name
        return None

    @staticmethod
    def get_currencies() -> list[str]:
        """Get all currency"""
        return [c.name for c in Currency]

    def set_currency(self, selected: str):
        """Set currency"""
        self._set_consumptions_settings(
            ConsumptionProperties.CURRENCY, Currency[selected].value
        )

    async def async_set_currency(self, selected: str):
        """Async set currency"""
        await self._async_set_consumptions_settings(
            ConsumptionProperties.CURRENCY, Currency[selected].value
        )

    @property
    def gas_energy_unit(self) -> Optional[str]:
        """Get gas energy unit"""
        gas_energy_unit = self.consumptions_settings.get(
            ConsumptionProperties.GAS_ENERGY_UNIT, None
        )
        if gas_energy_unit in list(GasEnergyUnit):
            return GasEnergyUnit(gas_energy_unit).name
        return None

    @staticmethod
    def get_gas_energy_units() -> list[str]:
        """Get all gas energy unit"""
        return [c.name for c in GasEnergyUnit]

    def set_gas_energy_unit(self, selected: str):
        """Set gas energy unit"""
        self._set_consumptions_settings(
            ConsumptionProperties.GAS_ENERGY_UNIT, GasEnergyUnit[selected].value
        )

    async def async_set_gas_energy_unit(self, selected: str):
        """Async set gas energy unit"""
        await self._async_set_consumptions_settings(
            ConsumptionProperties.GAS_ENERGY_UNIT, GasEnergyUnit[selected].value
        )

    @property
    def gas_consumption_for_heating_last_month(self) -> Optional[int]:
        """Get gas consumption for heatig last month"""
        energy_account_last_month = self.energy_account.get("LastMonth", None)
        if not energy_account_last_month:
            return None
        return energy_account_last_month[0].get("gas", None)

    @property
    def electricity_consumption_for_heating_last_month(self) -> Optional[int]:
        """Get electricity consumption for heating last month"""
        energy_account_last_month = self.energy_account.get("LastMonth", None)
        if not energy_account_last_month:
            return None
        return energy_account_last_month[0].get("elect", None)

    @property
    def electricity_consumption_for_cooling_last_month(self) -> Optional[int]:
        """Get electricity consumption for cooling last month"""
        energy_account_last_month = self.energy_account.get("LastMonth", None)
        if not energy_account_last_month:
            return None
        return energy_account_last_month[0].get("cool", None)

    @property
    def gas_consumption_for_water_last_month(self) -> Optional[int]:
        """Get gas consumption for water last month"""
        energy_account_last_month = self.energy_account.get("LastMonth", None)
        if not energy_account_last_month or len(energy_account_last_month) < 2:
            return None
        return energy_account_last_month[1].get("gas", None)

    @property
    def electricity_consumption_for_water_last_month(self) -> Optional[int]:
        """Get electricity consumption for water last month"""
        energy_account_last_month = self.energy_account.get("LastMonth", None)
        if not energy_account_last_month or len(energy_account_last_month) < 2:
            return None
        return energy_account_last_month[1].get("elect", None)

    def set_elect_cost(self, value: float):
        """Set electric cost"""
        self._set_consumptions_settings(ConsumptionProperties.ELEC_COST, value)

    async def async_set_elect_cost(self, value: float):
        """Async set electric cost"""
        await self._async_set_consumptions_settings(
            ConsumptionProperties.ELEC_COST, value
        )

    def set_gas_cost(self, value: float):
        """Set gas cost"""
        self._set_consumptions_settings(ConsumptionProperties.GAS_COST, value)

    async def async_set_gas_cost(self, value: float):
        """Async set gas cost"""
        await self._async_set_consumptions_settings(
            ConsumptionProperties.GAS_COST, value
        )

    def _set_consumptions_settings(self, consumption_property: str, value: float):
        """Set consumption settings"""
        new_settings = self.consumptions_settings.copy()
        new_settings[consumption_property] = value
        self.api.set_consumptions_settings(self.gw, new_settings)
        self.consumptions_settings[consumption_property] = value

    async def _async_set_consumptions_settings(
        self, consumption_property: str, value: float
    ):
        """Async set consumption settings"""
        new_settings = self.consumptions_settings.copy()
        new_settings[consumption_property] = value
        await self.api.async_set_consumptions_settings(self.gw, new_settings)
        self.consumptions_settings[consumption_property] = value

    def set_water_heater_temperature(self, temperature: float):
        """Set water heater temperature"""
        self.set_item_by_id(DeviceProperties.DHW_TEMP, temperature)

    async def async_set_water_heater_temperature(self, temperature: float):
        """Async set water heater temperature"""
        await self.async_set_item_by_id(DeviceProperties.DHW_TEMP, temperature)

    def set_water_heater_operation_mode(self, operation_mode: str):
        """Set water heater operation mode"""
        self.set_item_by_id(
            DeviceProperties.DHW_MODE,
            self._get_option_value(DeviceProperties.DHW_MODE, operation_mode),
        )

    async def async_set_water_heater_operation_mode(self, operation_mode: str):
        """Async set water heater operation mode"""
        await self.async_set_item_by_id(
            DeviceProperties.DHW_MODE,
            self._get_option_value(DeviceProperties.DHW_MODE, operation_mode),
        )

    def set_automatic_thermoregulation(self, auto_thermo: bool):
        """Set automatic thermoregulation"""
        self.set_item_by_id(
            DeviceProperties.AUTOMATIC_THERMOREGULATION, 1.0 if auto_thermo else 0.0
        )

    async def async_set_automatic_thermoregulation(self, auto_thermo: bool):
        """Async set automatic thermoregulation"""
        await self.async_set_item_by_id(
            DeviceProperties.AUTOMATIC_THERMOREGULATION, 1.0 if auto_thermo else 0.0
        )

    def set_hybrid_mode(self, hybrid_mode: str):
        """Set hybrid mode"""
        self.set_item_by_id(
            DeviceProperties.HYBRID_MODE,
            self._get_option_value(DeviceProperties.HYBRID_MODE, hybrid_mode),
        )

    async def async_set_hybrid_mode(self, hybrid_mode: str):
        """Async set hybrid mode"""
        await self.async_set_item_by_id(
            DeviceProperties.HYBRID_MODE,
            self._get_option_value(DeviceProperties.HYBRID_MODE, hybrid_mode),
        )

    def set_buffer_control_mode(self, buffer_control_mode: str):
        """Set buffer control mode"""
        self.set_item_by_id(
            DeviceProperties.BUFFER_CONTROL_MODE,
            self._get_option_value(
                DeviceProperties.BUFFER_CONTROL_MODE, buffer_control_mode
            ),
        )

    async def async_set_buffer_control_mode(self, buffer_control_mode: str):
        """Async set buffer control mode"""
        await self.async_set_item_by_id(
            DeviceProperties.BUFFER_CONTROL_MODE,
            self._get_option_value(
                DeviceProperties.BUFFER_CONTROL_MODE, buffer_control_mode
            ),
        )

    def set_is_quiet(self, is_quiet: bool):
        """Set is quiet"""
        self.set_item_by_id(DeviceProperties.IS_QUIET, 1.0 if is_quiet else 0.0)

    async def async_set_is_quiet(self, is_quiet: bool):
        """Async set is quiet"""
        await self.async_set_item_by_id(
            DeviceProperties.IS_QUIET, 1.0 if is_quiet else 0.0
        )

    def set_plant_mode(self, plant_mode: PlantMode):
        """Set plant mode"""
        self.set_item_by_id(DeviceProperties.PLANT_MODE, plant_mode.value)

    async def async_set_plant_mode(self, plant_mode: PlantMode):
        """Async set plant mode"""
        await self.async_set_item_by_id(DeviceProperties.PLANT_MODE, plant_mode.value)

    def set_zone_mode(self, zone_mode: ZoneMode, zone: int):
        """Set zone mode"""
        self.set_item_by_id(ThermostatProperties.ZONE_MODE, zone_mode.value, zone)

    async def async_set_zone_mode(self, zone_mode: ZoneMode, zone: int):
        """Async set zone mode"""
        await self.async_set_item_by_id(
            ThermostatProperties.ZONE_MODE, zone_mode.value, zone
        )

    def set_comfort_temp(self, temp: float, zone: int):
        """Set comfort temp"""
        self.set_item_by_id(ThermostatProperties.ZONE_COMFORT_TEMP, temp, zone)

    async def async_set_comfort_temp(self, temp: float, zone: int):
        """Async set comfort temp"""
        await self.async_set_item_by_id(
            ThermostatProperties.ZONE_COMFORT_TEMP, temp, zone
        )

    def set_heating_flow_temp(self, temp: float, zone: int):
        """Set heating flow temp"""
        self.set_item_by_id(ThermostatProperties.HEATING_FLOW_TEMP, temp, zone)

    async def async_set_heating_flow_temp(self, temp: float, zone: int):
        """Async set heating flow temp"""
        await self.async_set_item_by_id(
            ThermostatProperties.HEATING_FLOW_TEMP, temp, zone
        )

    def set_heating_flow_offset(self, offset: float, zone: int):
        """Set heating flow offset"""
        self.set_item_by_id(ThermostatProperties.HEATING_FLOW_OFFSET, offset, zone)

    async def async_set_heating_flow_offset(self, offset: float, zone: int):
        """Async set heating flow offset"""
        await self.async_set_item_by_id(
            ThermostatProperties.HEATING_FLOW_OFFSET, offset, zone
        )

    def _set_item_by_id(
        self,
        item_id: str,
        value: float,
        zone_number: int = 0,
    ):
        for item in self.data.get("items", list[dict[str, Any]]()):
            if item.get("id") == item_id and item.get(PropertyType.ZONE) == zone_number:
                item[PropertyType.VALUE] = value
                break

    def set_item_by_id(
        self,
        item_id: str,
        value: float,
        zone_number: int = 0,
    ):
        """Set item attribute on device"""
        current_value = self._get_item_by_id(item_id, PropertyType.VALUE, zone_number)
        self.api.set_property(
            self.gw,
            zone_number,
            self.features,
            item_id,
            value,
            current_value,
            self.umsys,
        )
        self._set_item_by_id(item_id, value, zone_number)

    async def async_set_item_by_id(
        self,
        item_id: str,
        value: float,
        zone_number: int = 0,
    ):
        """Async set item attribute on device"""
        current_value = self._get_item_by_id(item_id, PropertyType.VALUE, zone_number)
        await self.api.async_set_property(
            self.gw,
            zone_number,
            self.features,
            item_id,
            value,
            current_value,
            self.umsys,
        )
        self._set_item_by_id(item_id, value, zone_number)

    @staticmethod
    def _create_holiday_end_date(holiday_end: Optional[date]):
        return (
            None
            if holiday_end is None
            else holiday_end.strftime(HOLIDAY_DATE_FORMAT)
        )

    def _set_holiday(self, holiday_end_date: Optional[str]):
        for item in self.data.get("items", list[dict[str, Any]]()):
            if item.get("id") == DeviceProperties.HOLIDAY:
                item[PropertyType.VALUE] = False if holiday_end_date is None else True
                item[PropertyType.EXPIRES_ON] = (
                    None if holiday_end_date is None else holiday_end_date
                )
                break

    def set_holiday(self, holiday_end: date):
        """Set holiday on device"""
        holiday_end_date = self._create_holiday_end_date(holiday_end)
        self.api.set_holiday(self.gw, holiday_end_date)
        self._set_holiday(holiday_end_date)

    async def async_set_holiday(self, holiday_end: date):
        """Async set holiday on device"""
        holiday_end_date = self._create_holiday_end_date(holiday_end)
        await self.api.async_set_holiday(self.gw, holiday_end_date)
        self._set_holiday(holiday_end_date)

    def _calc_energy_account(self) -> dict[str, Any]:
        """Calculate the energy account"""
        return {
            "LastMonth": [
                {
                    "elect": self._calc_last_month_energy(
                        ConsumptionType.CENTRAL_HEATING_TOTAL_ENERGY
                    ),
                    "cool": self._calc_last_month_energy(
                        ConsumptionType.CENTRAL_COOLING_TOTAL_ENERGY
                    ),
                }
            ]
        }

    def _calc_last_month_energy(self, consumption_type: ConsumptionType) -> float:
        """Calculate last month's energy of one consumption type.

        The LAST_YEAR sequence holds one value per month, from January of
        last year up to last month, in the plant's time zone: its last value
        is last month's total. Without it, add up last month's days from the
        LAST_MONTH daily sequence.
        """
        monthly = self._consumption_values(
            consumption_type, ConsumptionTimeInterval.LAST_YEAR
        )
        if monthly and monthly[-1] is not None:
            return monthly[-1]
        daily = self._consumption_values(
            consumption_type, ConsumptionTimeInterval.LAST_MONTH
        )
        return sum(daily[: _last_month_days(len(daily))])

    def _consumption_values(
        self,
        consumption_type: ConsumptionType,
        time_interval: ConsumptionTimeInterval,
    ) -> list[Any]:
        """Return the values of a consumption sequence, or [] without one."""
        for sequence in self.consumptions_sequences:
            if (
                sequence["k"] == consumption_type.value
                and sequence["p"] == time_interval.value
            ):
                return sequence["v"] or []
        return []

    def update_energy(self) -> None:
        """Update the device energy settings from the cloud"""
        super().update_energy()

        # These settings only for official clients
        self.consumptions_settings = self.api.get_consumptions_settings(self.gw)
        # Last month consumption in kwh
        self.energy_account = self.api.get_energy_account(self.gw)

        if not self.energy_account.get("LastMonth"):
            self.energy_account = self._calc_energy_account()

    async def async_update_energy(self) -> None:
        """Async update the device energy settings from the cloud"""
        (_, self.consumptions_settings, self.energy_account) = await asyncio.gather(
            super().async_update_energy(),
            # These settings only for official clients
            self.api.async_get_consumptions_settings(self.gw),
            # Last month consumption in kwh
            self.api.async_get_energy_account(self.gw),
        )

        if not self.energy_account.get("LastMonth"):
            self.energy_account = self._calc_energy_account()
