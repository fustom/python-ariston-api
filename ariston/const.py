"""Constants for ariston module"""

from enum import Enum, IntEnum, StrEnum, unique
from typing import Final, Any

ARISTON_API_URL: Final[str] = "https://www.ariston-net.remotethermo.com/api/v2/"
ARISTON_LOGIN: Final[str] = "accounts/login"
# Web-app (R2) routes. The api/v2 operativeMode endpoint silently drops
# value 0 (GREEN) for Nuos Split — proven 2026-10-18 — while the web app's
# PlantHomeSlp/SetData applies it. GREEN writes go through these routes.
ARISTON_R2_BASE_URL: Final[str] = "https://www.ariston-net.remotethermo.com"
ARISTON_R2_LOGIN_PAGE: Final[str] = ARISTON_R2_BASE_URL + "/R2/Account/Login"
ARISTON_R2_HOME: Final[str] = ARISTON_R2_BASE_URL + "/R2/Home"
ARISTON_R2_SLP_GET_DATA: Final[str] = (
    ARISTON_R2_BASE_URL
    + "/R2/PlantHomeSlp/GetData/{0}?fetchSettings=true&fetchTimeProg=true"
)
ARISTON_R2_SLP_SET_DATA: Final[str] = ARISTON_R2_BASE_URL + "/R2/PlantHomeSlp/SetData/{0}"
# The energy a heat pump produced is only reported by the web app's metering page.
ARISTON_R2_METERING_GET_DATA: Final[str] = (
    ARISTON_R2_BASE_URL + "/R2/PlantMetering/GetData/{0}"
)
ARISTON_R2_USER_AGENT: Final[str] = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)
ARISTON_REMOTE: Final[str] = "remote"
ARISTON_VELIS: Final[str] = "velis"
HOLIDAY_DATE_FORMAT: Final[str] = "%Y-%m-%dT00:00:00"
ARISTON_PLANTS: Final[str] = "plants"
ARISTON_LITE: Final[str] = "lite"
ARISTON_DATA_ITEMS: Final[str] = "dataItems"
ARISTON_ZONES: Final[str] = "zones"
ARISTON_BSB_ZONES: Final[str] = "bsbZones"
ARISTON_REPORTS: Final[str] = "reports"
ARISTON_TIME_PROGS: Final[str] = "timeProgs"
ARISTON_BUS_ERRORS: Final[str] = "busErrors"
ARISTON_MENU_ITEMS: Final[str] = "menuItems"
ARISTON_USER_AGENT: Final[str] = "RestSharp/106.11.7.0"


class ExtendedStrEnum(StrEnum):
    """Extended Enum class"""

    @classmethod
    def list(cls, zn: int) -> list[dict[str, Any]]:
        """Return all enum values"""
        return [{"id": c.value, "zn": zn} for c in cls]


@unique
class PlantData(StrEnum):
    """Plant data enum"""

    PD = "plantData"
    Med = "medPlantData"
    Se = "sePlantData"
    Slp = "slpPlantData"
    Bsb = "bsbPlantData"


@unique
class PlantMode(Enum):
    """Plant mode enum"""

    UNDEFINED = -1
    SUMMER = 0
    WINTER = 1
    HEATING_ONLY = 2
    COOLING = 3
    COOLING_ONLY = 4
    OFF = 5
    HOLIDAY = 6


@unique
class ZoneMode(Enum):
    """Zone mode enum"""

    UNDEFINED = -1
    OFF = 0
    MANUAL_NIGHT = 1
    MANUAL = 2
    TIME_PROGRAM = 3


@unique
class BsbZoneMode(Enum):
    """BSB zone mode enum"""

    UNDEFINED = -1
    OFF = 0
    TIME_PROGRAM = 1
    MANUAL_NIGHT = 2
    MANUAL = 3


@unique
class DhwMode(Enum):
    """Dhw mode enum"""

    DISABLED = 0
    TIME_BASED = 1
    ALWAYS_ACTIVE = 2
    HC_HP = 3
    HC_HP_40 = 4
    GREEN = 5


@unique
class Weather(Enum):
    """Weather enum"""

    UNAVAILABLE = 0
    CLEAR = 1
    VARIABLE = 2
    CLOUDY = 3
    RAINY = 4
    RAINSTORM = 5
    SNOW = 6
    FOG = 7
    WINDY = 8
    CLEAR_BY_NIGHT = 129
    VARIABLE_BY_NIGHT = 130


@unique
class GasEnergyUnit(IntEnum):
    """Gas energy unit enum"""

    KWH = 0
    GIGA_JOULE = 1
    THERM = 2
    MEGA_BTU = 3
    SMC = 4
    CUBE_METER = 5


@unique
class GasType(IntEnum):
    """Gas type enum"""

    NATURAL_GAS = 0
    LPG = 1
    AIR_PROPANED = 2
    GPO = 3
    PROPANE = 4


@unique
class Currency(IntEnum):
    """Currency enum"""

    ARS = 1
    EUR = 2
    BYN = 3
    CNY = 4
    HRK = 5
    CZK = 6
    DKK = 7
    HKD = 8
    HUF = 9
    IRR = 10
    KZT = 11
    CHF = 12
    MOP = 13
    PLZ = 14
    RON = 15
    RUB = 16
    TRY = 17
    UAH = 18
    GBP = 19
    USD = 20


@unique
class SystemType(Enum):
    """System type enum"""

    UNKNOWN = -1
    GALILEO1 = 1
    GALILEO2 = 2
    GALEVO = 3
    VELIS = 4
    BSB = 5


@unique
class Brands(Enum):
    """Brands enum"""

    Ariston = 1
    Chaffoteaux = 2
    Elco = 3
    Atag = 4
    Nti = 5
    Htp = 6
    Racold = 7


class WaterHeaterMode(Enum):
    """Base class for water heater modes"""


@unique
class BsbOperativeMode(WaterHeaterMode):
    """BSB operative mode enum"""

    OFF = 0
    ON = 1


@unique
class LuxPlantMode(WaterHeaterMode):
    """Lux plant mode enum"""

    MANUAL = 1
    PROGRAM = 5
    BOOST = 9


@unique
class EvoPlantMode(WaterHeaterMode):
    """Evo plant mode enum"""

    MANUAL = 1
    PROGRAM = 5


@unique
class VelisPlantMode(WaterHeaterMode):
    """Velis plant mode enum"""

    MANUAL = 1
    PROGRAM = 5
    NIGHT = 8


@unique
class NuosSplitPlantMode(Enum):
    """NuosSplit plant mode enum (slpPlantData `mode` / R2 `plantMode`).

    Verified on a real VELIS NuosSplit (2026-11-25): the official app shows
    "Programmé" for 1 and "Manuel" for 2. Members stay in MANUAL, PROGRAM
    order so the exposed options keep the same order.
    """

    MANUAL = 2
    PROGRAM = 1


class NuosSplitOperativeMode(WaterHeaterMode):
    """NuosSplit operative mode enum.

    Official range (web app, 2026-10-18): Green=0, Comfort=1, Fast=2,
    Auto=3, HcHp=4, Electric=5, GreenPlus=6. Only the modes the device
    reliably accepts are exposed; value 3 was mislabeled IMEMORY before.
    IMEMORY is kept as a deprecated alias of AUTO so existing callers
    (attribute access and the string-based device setter) keep working;
    iteration and the mode options stay on the canonical AUTO name.
    """

    GREEN = 0
    COMFORT = 1
    FAST = 2
    AUTO = 3
    IMEMORY = 3  # deprecated alias of AUTO (pre-rename public name)
    GREEN_PLUS = 6


@unique
class NuosSplitHpState(Enum):
    """NuosSplit heat pump state (slpPlantData `hpState`).

    Values from the official web app enum `eSlpHpState` (2026-11-27).
    """

    LOCKOUT = 0
    IDLE = 1
    HEATING = 2
    ANTILEGIONELLA = 3
    ANTIFREEZE = 4


@unique
class LydosPlantMode(WaterHeaterMode):
    """Lydos hybrid plant mode enum"""

    IMEMORY = 1
    GREEN = 2
    PROGRAM = 6
    BOOST = 7


@unique
class WheType(Enum):
    """Whe type enum"""

    Unknown = -1
    Evo = 1
    LydosHybrid = 2
    Lydos = 3
    NuosSplit = 4
    Andris2 = 5
    Evo2 = 6
    Lux2 = 7
    Lux = 8


@unique
class ConsumptionType(Enum):
    """Consumption type"""

    CENTRAL_HEATING_TOTAL_ENERGY = 1
    DOMESTIC_HOT_WATER_TOTAL_ENERGY = 2
    CENTRAL_COOLING_TOTAL_ENERGY = 3
    CENTRAL_HEATING_GAS = 7
    DOMESTIC_HOT_WATER_HEATING_PUMP_ELECTRICITY = 8
    DOMESTIC_HOT_WATER_RESISTOR_ELECTRICITY = 9
    DOMESTIC_HOT_WATER_GAS = 10
    CENTRAL_HEATING_ELECTRICITY = 20
    DOMESTIC_HOT_WATER_ELECTRICITY = 21


@unique
class ConsumptionTimeInterval(Enum):
    """Consumption time interval"""

    # I am not sure. This is just a guess.

    LAST_DAY = 1
    LAST_WEEK = 2
    LAST_MONTH = 3
    LAST_YEAR = 4


@unique
class MeteringTab(StrEnum):
    """Web app metering tab"""

    CONSUMED_ELECTRICITY = "ConsumedElectricity"
    PRODUCED_ENERGY = "ProducedEnergy"


@unique
class MeteringSeries(StrEnum):
    """Web app metering series"""

    HEATING = "Heating"
    DHW = "Dhw"
    COOLING = "Cooling"


@unique
class MeteringPeriod(StrEnum):
    """Web app metering period"""

    CURRENT_DAY = "CurrentDay"
    PREVIOUS_DAY = "PreviousDay"
    CURRENT_MONTH = "CurrentMonth"
    PREVIOUS_MONTH = "PreviousMonth"
    CURRENT_YEAR = "CurrentYear"
    PREVIOUS_YEAR = "PreviousYear"


class DeviceAttribute:
    """Constants for device attributes"""

    GW: Final[str] = "gw"  # gwId
    HPMP_SYS: Final[str] = "hpmpSys"
    IS_OFFLINE_48H: Final[str] = "isOffline48H"
    LNK: Final[str] = "lnk"  # gwLink
    LOC: Final[str] = "loc"  # location
    CONSUMPTION_SETTINGS: Final[str] = "consumptionsSettings"
    GEOFENCE_CONFIG: Final[str] = "geofenceConfig"
    MQTT_API_VERSION: Final[str] = "mqttApiVersion"  # mqttApiVersion
    NAME: Final[str] = "name"  # plantName
    SN: Final[str] = "sn"  # gwSerial
    SYS: Final[str] = "sys"  # gwSysType
    TC_BY_GUEST: Final[str] = "tcByGuest"  # controlledByGuest
    UTC_OFT: Final[str] = "utcOft"
    WEATHER_PROVIDER: Final[str] = "weatherProvider"


class GalevoDeviceAttribute(DeviceAttribute):
    """Constants for galevo device attributes"""

    ZONES: Final[str] = "zones"
    SOLAR: Final[str] = "solar"
    CONV_BOILER: Final[str] = "convBoiler"
    HYBRID_SYS: Final[str] = "hybridSys"
    DHW_PROG_SUPPORTED: Final[str] = "dhwProgSupported"
    VIRTUAL_ZONES: Final[str] = "virtualZones"
    HAS_VMC: Final[str] = "hasVmc"
    HAS_EXT_TP: Final[str] = "hasExtTP"  # extendedTimeProg
    HAS_BOILER: Final[str] = "hasBoiler"
    PILOT_SUPPORTED: Final[str] = "pilotSupported"
    UMSYS: Final[str] = "umsys"
    IS_VMC_R2: Final[str] = "isVmcR2"
    IS_EVO2: Final[str] = "isEvo2"
    FW_VER: Final[str] = "fwVer"


class VelisDeviceAttribute(DeviceAttribute):
    """Constants for velis device attributes"""

    NOTIFY_ON_CONDENSATE_TANK_FULL: Final[str] = "notifyOnCondensateTankFull"
    NOTIFY_ON_ERRORS: Final[str] = "notifyOnErrors"
    NOTIFY_ON_READY_SHOWERS: Final[str] = "notifyOnReadyShowers"
    WHE_MODEL_TYPE: Final[str] = "wheModelType"
    WHE_TYPE: Final[str] = "wheType"


class ZoneAttribute:
    """Constants for zone attributes"""

    NUM: Final[str] = "num"
    NAME: Final[str] = "name"
    ROOM_SENS: Final[str] = "roomSens"
    GEOFENCE_DEROGA: Final[str] = "geofenceDeroga"
    IS_HIDDEN: Final[str] = "isHidden"


class CustomDeviceFeatures:
    """Constants for custom device features"""

    HAS_COOLING: Final[str] = "hasCooling"
    HAS_DHW: Final[str] = "hasDhw"
    HAS_OUTSIDE_TEMP: Final[str] = "hasOutsideTemp"


class DeviceFeatures:
    """Constants for device features"""

    AUTO_THERMO_REG: Final[str] = "autoThermoReg"
    BMS_ACTIVE: Final[str] = "bmsActive"
    BUFFER_TIME_PROG_AVAILABLE: Final[str] = "bufferTimeProgAvailable"
    CASCDE_SYS: Final[str] = "cascadeSys"
    CONV_BOILER: Final[str] = "convBoiler"
    DHW_BOILER_PRESENT: Final[str] = "dhwBoilerPresent"
    DHW_HIDDEN: Final[str] = "dhwHidden"
    DHW_MODE_CHANGEABLE: Final[str] = "dhwModeChangeable"
    DHW_PROG_SUPPORTED: Final[str] = "dhwProgSupported"
    DICTINCT_HEAT_COOL_SETPOINT: Final[str] = "distinctHeatCoolSetpoints"
    EXTENDED_TIME_PROG: Final[str] = "extendedTimeProg"
    HAS_BOILER: Final[str] = "hasBoiler"
    HAS_EM20: Final[str] = "hasEm20"
    HAS_FIREPLACE: Final[str] = "hasFireplace"
    HAS_METERING: Final[str] = "hasMetering"
    HAS_SLP: Final[str] = "hasSlp"  # Low Pressure Pump
    HAS_TWO_COOLING_TEMP: Final[str] = "hasTwoCoolingTemp"
    HAS_VMC: Final[str] = "hasVmc"
    HAS_ZONE_NAMES: Final[str] = "hasZoneNames"
    HP_CASCADE_CONFIG: Final[str] = "hpCascadeConfig"
    HP_CASCADE_SYS: Final[str] = "hpCascadeSys"
    HP_SYS: Final[str] = "hpSys"
    HV_INPUT_OFF: Final[str] = "hvInputOff"
    HYBRID_SYS: Final[str] = "hybridSys"
    IS_EVO2: Final[str] = "isEvo2"
    IS_VMC_R2: Final[str] = "isVmcR2"
    PILOT_SUPPORTED: Final[str] = "pilotSupported"
    PRE_HEATING_SUPPORTED: Final[str] = "preHeatingSupported"
    SOLAR: Final[str] = "solar"
    VIRTUAL_ZONES: Final[str] = "virtualZones"
    ZONES: Final[str] = "zones"
    WEATHER_PROVIDER: Final[str] = "weatherProvider"


class VelisBaseDeviceProperties:
    """Contants for VelisBase device properties"""

    GW: Final[str] = "gw"
    MODE: Final[str] = "mode"
    ON: Final[str] = "on"


class EvoOneDeviceProperties(VelisBaseDeviceProperties):
    """Contants for Velis Evo device properties"""

    AV_SHW: Final[str] = "avShw"
    ECO: Final[str] = "eco"
    MAX_AV_SHW: Final[str] = "maxAvShw"
    MAX_REQ_SHW: Final[str] = "maxReqShw"
    PROC_REQ_SHW: Final[str] = "procReqShw"
    REQ_SHW: Final[str] = "reqShw"
    RM_TM: Final[str] = "rmTm"
    SHW_P1: Final[str] = "shwP1"
    STATE: Final[str] = "state"
    TEMP: Final[str] = "temp"
    TM_P1: Final[str] = "tmP1"


class VelisDeviceProperties(VelisBaseDeviceProperties):
    """Contants for Velis device properties"""

    PROC_REQ_TEMP: Final[str] = "procReqTemp"


class NuosSplitProperties(VelisDeviceProperties):
    """Constants for NuosSplit device properties"""

    WATER_TEMP: Final[str] = "waterTemp"
    COMFORT_TEMP: Final[str] = "comfortTemp"
    REDUCED_TEMP: Final[str] = "reducedTemp"
    OP_MODE: Final[str] = "opMode"
    BOOST_ON: Final[str] = "boostOn"
    HP_STATE: Final[str] = "hpState"
    HOLIDAY_UNTIL: Final[str] = "holidayUntil"


class EvoLydosDeviceProperties(VelisDeviceProperties):
    """Constants for evo and lydos device properties"""

    ANTI_LEG: Final[str] = "antiLeg"
    AV_SHW: Final[str] = "avShw"
    HEAT_REQ: Final[str] = "heatReq"
    REQ_TEMP: Final[str] = "reqTemp"
    TEMP: Final[str] = "temp"


class EvoDeviceProperties(EvoLydosDeviceProperties):
    """Contants for Velis Evo device properties"""

    ECO: Final[str] = "eco"
    PWR_OPT: Final[str] = "pwrOpt"
    RM_TM: Final[str] = "rmTm"


class LydosDeviceProperties(EvoLydosDeviceProperties):
    """Contants for Velis Lydos device properties"""

    BOOST_REQ_TEMP: Final[str] = "boostReqTemp"


class BsbDeviceProperties:
    """Constants for bsb device properties."""

    DHW_COMF_TEMP: Final[str] = "dhwComfTemp"
    DHW_ENABLED: Final[str] = "dhwEnabled"
    DHW_MODE: Final[str] = "dhwMode"
    DHW_PROG_READ_ONLY: Final[str] = "dhwProgReadOnly"
    DHW_REDU_TEMP: Final[str] = "dhwReduTemp"
    DHW_STORAGE_TEMP_ERROR: Final[str] = "dhwStorageTempError"
    DHW_TEMP: Final[str] = "dhwTemp"
    FLAME: Final[str] = "flame"
    GW: Final[str] = "gw"
    HAS_DHW_TEMP: Final[str] = "hasDhwTemp"
    HAS_OUT_TEMP: Final[str] = "hasOutTemp"
    HP_ON: Final[str] = "hpOn"
    OUTSIDE_TEMP_ERROR: Final[str] = "outsideTempError"
    OUT_TEMP: Final[str] = "outTemp"
    ZONES: Final[str] = "zones"


class BsbZoneProperties:
    """Constants for bsb zone properties."""

    CH_COMF_TEMP: Final[str] = "chComfTemp"
    CH_PROT_TEMP: Final[str] = "chProtTemp"
    CH_RED_TEMP: Final[str] = "chRedTemp"
    COOL_COMF_TEMP: Final[str] = "coolComfTemp"
    COOLING_ON: Final[str] = "coolingOn"
    COOL_PROT_TEMP: Final[str] = "coolProtTemp"
    COOL_RED_TEMP: Final[str] = "coolRedTemp"
    DESIRED_ROOM_TEMP: Final[str] = "desiredRoomTemp"
    HAS_ROOM_SENS: Final[str] = "hasRoomSens"
    HEATING_ON: Final[str] = "heatingOn"
    HEAT_OR_COOL_REQ: Final[str] = "heatOrCoolReq"
    HOLIDAYS: Final[str] = "holidays"
    MODE: Final[str] = "mode"
    ROOM_TEMP: Final[str] = "roomTemp"
    ROOM_TEMP_ERROR: Final[str] = "roomTempError"
    USE_REDUCED_OPERATION_MODE_ON_HOLIDAY: Final[str] = (
        "useReducedOperationModeOnHoliday"
    )


class MedDeviceSettings:
    """Constatns for Med device settings"""

    MED_ANTILEGIONELLA_ON_OFF: Final[str] = "MedAntilegionellaOnOff"
    MED_HEATING_RATE: Final[str] = "MedHeatingRate"
    MED_MAX_SETPOINT_TEMPERATURE: Final[str] = "MedMaxSetpointTemperature"
    MED_MAX_SETPOINT_TEMPERATURE_MAX: Final[str] = "MedMaxSetpointTemperatureMax"
    MED_MAX_SETPOINT_TEMPERATURE_MIN: Final[str] = "MedMaxSetpointTemperatureMin"


class SeDeviceSettings:
    """Constatns for Se device settings"""

    SE_ANTILEGIONELLA_ON_OFF: Final[str] = "SeAntilegionellaOnOff"
    SE_ANTI_COOLING_ON_OFF: Final[str] = "SeAntiCoolingOnOff"
    SE_NIGHT_MODE_ON_OFF: Final[str] = "SeNightModeOnOff"
    SE_PERMANENT_BOOST_ON_OFF: Final[str] = "SePermanentBoostOnOff"
    SE_MAX_SETPOINT_TEMPERATURE: Final[str] = "SeMaxSetpointTemperature"
    SE_MAX_SETPOINT_TEMPERATURE_MAX: Final[str] = "SeMaxSetpointTemperatureMax"
    SE_MAX_SETPOINT_TEMPERATURE_MIN: Final[str] = "SeMaxSetpointTemperatureMin"
    SE_ANTI_COOLING_TEMPERATURE: Final[str] = "SeAntiCoolingTemperature"
    SE_ANTI_COOLING_TEMPERATURE_MAX: Final[str] = "SeAntiCoolingTemperatureMax"
    SE_ANTI_COOLING_TEMPERATURE_MIN: Final[str] = "SeAntiCoolingTemperatureMin"
    SE_MAX_GREEN_SETPOINT_TEMPERATURE: Final[str] = "SeMaxGreenSetpointTemperature"
    SE_HEATING_RATE: Final[str] = "SeHeatingRate"
    SE_NIGHT_BEGIN_AS_MINUTES: Final[str] = "SeNightBeginAsMinutes"
    SE_NIGHT_BEGIN_MIN_AS_MINUTES: Final[str] = "SeNightBeginMinAsMinutes"
    SE_NIGHT_BEGIN_MAX_AS_MINUTES: Final[str] = "SeNightBeginMaxAsMinutes"
    SE_NIGHT_END_AS_MINUTES: Final[str] = "SeNightEndAsMinutes"
    SE_NIGHT_END_MIN_AS_MINUTES: Final[str] = "SeNightEndMinAsMinutes"
    SE_NIGHT_END_MAX_AS_MINUTES: Final[str] = "SeNightEndMaxAsMinutes"


class SlpDeviceSettings:
    """Constatns for Slp device settings"""

    SLP_MAX_GREEN_TEMPERATURE: Final[str] = "SlpMaxGreenTemperature"
    SLP_MAX_SETPOINT_TEMPERATURE: Final[str] = "SlpMaxSetpointTemperature"
    SLP_MAX_SETPOINT_TEMPERATURE_MIN: Final[str] = "SlpMaxSetpointTemperatureMin"
    SLP_MAX_SETPOINT_TEMPERATURE_MAX: Final[str] = "SlpMaxSetpointTemperatureMax"
    SLP_MIN_SETPOINT_TEMPERATURE: Final[str] = "SlpMinSetpointTemperature"
    SLP_MIN_SETPOINT_TEMPERATURE_MIN: Final[str] = "SlpMinSetpointTemperatureMin"
    SLP_MIN_SETPOINT_TEMPERATURE_MAX: Final[str] = "SlpMinSetpointTemperatureMax"
    SLP_ANTILEGIONELLA_ON_OFF: Final[str] = "SlpAntilegionellaOnOff"
    SLP_PRE_HEATING_ON_OFF: Final[str] = "SlpPreHeatingOnOff"
    SLP_HEATING_RATE: Final[str] = "SlpHeatingRate"
    SLP_HC_HP_MODE: Final[str] = "SlpHcHpMode"


class DeviceProperties(ExtendedStrEnum):
    """Constants for device properties"""

    PLANT_MODE = "PlantMode"
    IS_FLAME_ON = "IsFlameOn"
    IS_HEATING_PUMP_ON = "IsHeatingPumpOn"
    HOLIDAY = "Holiday"
    OUTSIDE_TEMP = "OutsideTemp"
    WEATHER = "Weather"
    HEATING_CIRCUIT_PRESSURE = "HeatingCircuitPressure"
    CH_FLOW_TEMP = "ChFlowTemp"
    CH_FLOW_SETPOINT_TEMP = "ChFlowSetpointTemp"
    DHW_TEMP = "DhwTemp"
    DHW_STORAGE_TEMPERATURE = "DhwStorageTemperature"
    DHW_TIMEPROG_COMFORT_TEMP = "DhwTimeProgComfortTemp"
    DHW_TIMEPROG_ECONOMY_TEMP = "DhwTimeProgEconomyTemp"
    DHW_MODE = "DhwMode"
    AUTOMATIC_THERMOREGULATION = "AutomaticThermoregulation"
    ANTILEGIONELLA_ON_OFF = "AntilegionellaOnOff"
    ANTILEGIONELLA_TEMP = "AntilegionellaTemp"
    ANTILEGIONELLA_FREQ = "AntilegionellaFreq"
    HYBRID_MODE = "HybridMode"
    BUFFER_CONTROL_MODE = "BufferControlMode"
    BUFFER_TIME_PROG_COMFORT_HEATING_TEMP = "BufferTimeProgComfortHeatingTemp"
    BUFFER_TIME_PROG_ECONOMY_HEATING_TEMP = "BufferTimeProgEconomyHeatingTemp"
    BUFFER_TIME_PROG_COMFORT_COOLING_TEMP = "BufferTimeProgComfortCoolingTemp"
    BUFFER_TIME_PROG_ECONOMY_COOLING_TEMP = "BufferTimeProgEconomyCoolingTemp"
    IS_QUIET = "IsQuite"  # ariston misspelled IsQuiet


class ThermostatProperties(ExtendedStrEnum):
    """Constants for thermostat properties"""

    ZONE_MEASURED_TEMP = "ZoneMeasuredTemp"
    ZONE_DESIRED_TEMP = "ZoneDesiredTemp"
    ZONE_COMFORT_TEMP = "ZoneComfortTemp"
    ZONE_MODE = "ZoneMode"
    ZONE_HEAT_REQUEST = "ZoneHeatRequest"
    ZONE_ECONOMY_TEMP = "ZoneEconomyTemp"
    ZONE_DEROGA = "ZoneDeroga"
    ZONE_IS_ZONE_PILOT_ON = "IsZonePilotOn"
    ZONE_VIRT_TEMP_OFFSET_HEAT = "VirtTempOffsetHeat"
    HEATING_FLOW_TEMP = "HeatingFlowTemp"
    HEATING_FLOW_OFFSET = "HeatingFlowOffset"
    COOLING_FLOW_TEMP = "CoolingFlowTemp"
    COOLING_FLOW_OFFSET = "CoolingFlowOffset"
    ZONE_NAME = "ZoneName"
    VIRT_TEMP_SETPOINT_HEAT = "VirtTempSetpointHeat"
    VIRT_TEMP_SETPOINT_COOL = "VirtTempSetpointCool"
    VIRT_COMFORT_TEMP = "VirtComfortTemp"
    VIRT_REDUCED_TEMP = "VirtReducedTemp"
    ZONE_VIRT_TEMP_OFFSET_COOL = "VirtTempOffsetCool"


class ConsumptionProperties:
    """Constants for consumption properties"""

    CURRENCY: Final[str] = "currency"
    GAS_TYPE: Final[str] = "gasType"
    GAS_ENERGY_UNIT: Final[str] = "gasEnergyUnit"
    ELEC_COST: Final[str] = "elecCost"
    GAS_COST: Final[str] = "gasCost"


class PropertyType:
    """Constants for property types"""

    VALUE: Final[str] = "value"
    OPTIONS: Final[str] = "options"
    OPT_TEXTS: Final[str] = "optTexts"
    UNIT: Final[str] = "unit"
    MIN: Final[str] = "min"
    MAX: Final[str] = "max"
    STEP: Final[str] = "step"
    DECIMALS: Final[str] = "decimals"
    ZONE: Final[str] = "zone"
    EXPIRES_ON: Final[str] = "expiresOn"
    ALLOWED_OPTIONS: Final[str] = "allowedOptions"


class BusErrorsProperties:
    """Constants for bus errors properties"""

    GW: Final[str] = "gw"
    TIMESTAMP: Final[str] = "timestamp"
    FAULT: Final[str] = "fault"
    MULT: Final[str] = "mult"
    CODE: Final[str] = "code"
    PRI: Final[str] = "pri"
    ERR_DEX: Final[str] = "errDex"
    RES: Final[str] = "res"
    BLK: Final[str] = "blk"


class MenuItemNames(IntEnum):
    """Constants for menu items"""

    CH_RETURN_TEMP = 124
    SIGNAL_STRENGTH = 119
    CH_FLOW_TEMP_BOILER = 123
    GAS_POWER = 125
    DHW_FLOW_RATE = 127
    PUMP_MODULATION = 115
    CH_BACKUP_RESISTANCE_1 = 337
    HP_MODE = 340
    HP_OUTSIDE_AIR_TEMP = 341
    HP_WATER_FLOW_TEMP = 348
    CH_FLOW_TEMP_SYSTEM = 349

    @classmethod
    def values(cls) -> str:
        """Return all menu items values"""
        return ",".join(str(c.value) for c in cls)

    @classmethod
    def core_values(cls) -> str:
        """Return the established menu items that work on all GALEVO devices."""
        return ",".join(
            str(item.value) for item in (cls.CH_RETURN_TEMP, cls.SIGNAL_STRENGTH)
        )

    @classmethod
    def hybrid_groups(cls) -> tuple[tuple["MenuItemNames", ...], ...]:
        """Return small groups of optional menu items for hybrid and heat pump systems."""
        return (
            (cls.CH_FLOW_TEMP_BOILER, cls.GAS_POWER, cls.PUMP_MODULATION),
            (cls.CH_FLOW_TEMP_SYSTEM, cls.HP_WATER_FLOW_TEMP),
            (cls.CH_BACKUP_RESISTANCE_1, cls.HP_MODE, cls.HP_OUTSIDE_AIR_TEMP),
            (cls.DHW_FLOW_RATE,),
        )
