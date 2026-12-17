"""Typed capabilities, built from what a device exposes.

A device is the sum of its capabilities: an Aqara climate sensor is
`Temperature + Humidity + Pressure + Battery + LinkQuality`. Every capability
reads its value from the shared live state, so reads never touch the network.
"""

from .capability import (
    Capability,
    CapabilityType,
    RawFeature,
)
from .controls import (
    Climate,
    ClimateState,
    Cover,
    CoverState,
    Fan,
    FanState,
    Lock,
    LockState,
)
from .lights import (
    ColorMode,
    Light,
    LightState,
    ValueRange,
)
from .mapping import (
    AnyCapability,
    build_capabilities,
    find_default,
    shared_controls,
)
from .sensors import (
    CO2,
    PM10,
    PM25,
    VOC,
    Battery,
    BatteryLow,
    BinarySensor,
    CarbonMonoxide,
    Contact,
    Gas,
    Humidity,
    Illuminance,
    LinkQuality,
    NumericSensor,
    Occupancy,
    PowerMeter,
    PowerReading,
    Presence,
    Pressure,
    Smoke,
    SoilMoisture,
    Tamper,
    Temperature,
    VOCIndex,
    WaterLeak,
)
from .switches import (
    Switch,
)

__all__ = [
    "CO2",
    "PM10",
    "PM25",
    "VOC",
    "AnyCapability",
    "Battery",
    "BatteryLow",
    "BinarySensor",
    "Capability",
    "CapabilityType",
    "CarbonMonoxide",
    "Climate",
    "ClimateState",
    "ColorMode",
    "Contact",
    "Cover",
    "CoverState",
    "Fan",
    "FanState",
    "Gas",
    "Humidity",
    "Illuminance",
    "Light",
    "LightState",
    "LinkQuality",
    "Lock",
    "LockState",
    "NumericSensor",
    "Occupancy",
    "PowerMeter",
    "PowerReading",
    "Presence",
    "Pressure",
    "RawFeature",
    "Smoke",
    "SoilMoisture",
    "Switch",
    "Tamper",
    "Temperature",
    "VOCIndex",
    "ValueRange",
    "WaterLeak",
    "build_capabilities",
    "find_default",
    "shared_controls",
]
