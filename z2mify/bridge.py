from pydantic import BaseModel, ConfigDict, Field

from z2mify.device import DeviceType


class BridgeDefinition(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    vendor: str | None = None
    description: str | None = None
    exposes: list[object] = Field(default_factory=list)


class BridgeEndpoint(BaseModel):
    name: str | None = None


class BridgeDevice(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ieee_address: str
    friendly_name: str
    type: DeviceType = DeviceType.UNKNOWN
    power_source: str | None = None
    supported: bool = True
    interview_completed: bool = True
    disabled: bool = False
    endpoints: dict[str, BridgeEndpoint] = Field(default_factory=dict)
    definition: BridgeDefinition | None = None

    def endpoint_name(self, key: str) -> str:
        endpoint = self.endpoints.get(key)
        return key if endpoint is None or endpoint.name is None else endpoint.name


class BridgeGroupMember(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ieee_address: str
    endpoint: int | str | None = None


class BridgeGroup(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    friendly_name: str
    members: list[BridgeGroupMember] = Field(default_factory=list)
