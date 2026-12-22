"""Device domain models."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.common.enums.device import (
    DeviceArchitecture,
    DeviceControlOp,
    DeviceMessageType,
    DeviceOpStatus,
    DevicePlatform,
    DeviceType,
)
from pai.utils.helpers import get_date


class DeviceMessage(BaseModel):
    """
    Represents a request to execute a capability on a device.
    """

    type: DeviceMessageType  # The type of the device message, indicating the action to be performed (e.g., "invoke", "pause", "resume").
    operation: DeviceControlOp = (
        DeviceControlOp.NONE
    )  # The specific control operation to be performed on the device (e.g., "pause", "resume", "cancel").
    request_id: str = Field(
        default_factory=lambda: str(uuid.uuid4())
    )  # A unique identifier for the request, used to correlate responses.
    task_id: str | None = None  # The unique identifier of the task associated with this request.
    status: DeviceOpStatus = (
        DeviceOpStatus.NONE
    )  # The status of the request, indicating whether it was successful or failed.
    success: bool | None = (
        None  # An optional boolean indicating the success of the request (True for success, False for failure).
    )
    result: dict[str, Any] | None = (
        None  # An optional dictionary containing the result of the execution, if applicable.
    )
    error: str | None = None  # An optional error message if the execution failed.
    capability: str | None = None  # The capability to be executed.
    parameters: dict[str, Any] = Field(
        default_factory=dict
    )  # A dictionary of parameters required for executing the capability.
    timestamp: float | None = None  # An optional timestamp indicating when the request was created or processed.
    idempotency_key: str | None = (
        None  # Stable across retries/recovery: a device that already ran this key must not run it again.
    )
    attempt: int = 0  # 0 for the first send; increments on each retry/recovery re-send.
    timeout_seconds: float | None = (
        None  # Time limit the backend gave this call (None: no limit). The device stops the plugin when it is exceeded instead of letting it run on unseen.
    )
    source_device_id: str | None = (
        None  # Device the request came from (None: web/schedule/agent). A device that has remote use switched off refuses invokes whose source is not itself.
    )


class DeviceFrame(BaseModel):
    """A frame RECEIVED from a device (parsed once at the WebSocket boundary).

    Typed so handlers never poke at raw dict keys. Unknown extras are kept.
    """

    model_config = ConfigDict(extra="allow")

    type: str
    request_id: str | None = None
    task_id: str | None = None
    result: Any | None = None
    success: bool | None = None
    error: str | None = None
    status: str | None = None  # control_ack: DeviceOpStatus value
    operation: str | None = None  # control_ack: DeviceControlOp value
    sequence: int | None = None  # stream.frame ordering
    data: Any | None = None  # stream.frame payload

    @property
    def failed(self) -> bool:
        return bool(self.error) or self.success is False


class DeviceStatus(StrEnum):
    """
    Device lifecycle state.

    StrEnum (not Enum) is critical: it makes
        str(DeviceStatus.ONLINE) == "online"
        DeviceStatus.ONLINE == "online"
    so accidental `str(status)` calls produce the correct value instead
    of "DeviceStatus.ONLINE". This eliminates the class of bug where
    enum reprs leak into DB columns.
    """

    ONLINE = "online"
    OFFLINE = "offline"
    CONNECTING = "connecting"
    ERROR = "error"
    UNKNOWN = "unknown"


class DeviceCapability(BaseModel):
    """
    Capability exposed by a device.

    Examples:
        browser
        filesystem.read
        filesystem.write
        notification
        camera
        microphone
        shell
    """

    name: str
    description: str | None = None

    # Optional metadata describing the capability.
    parameters: dict[str, Any] = Field(default_factory=dict)

    # Whether this capability requires explicit authorization.
    requires_authorization: bool = False

    # Optional risk classification used by the security layer.
    risk: str | None = None


class DeviceInfo(BaseModel):
    """Static and dynamic information about a device."""

    id: str
    name: str

    # Application information.
    app_version: str
    runtime_version: str

    # Device owner.
    user_id: str

    # Device platform information.
    platform: DevicePlatform
    architecture: DeviceArchitecture
    device_type: DeviceType
    platform_version: str | None = None
    os_version: str | None = None

    description: str | None = None
    status: DeviceStatus = DeviceStatus.UNKNOWN

    # Network information.
    hostname: str | None = None
    address: str | None = None
    port: int | None = None

    # Device capabilities.
    capabilities: list[DeviceCapability] = Field(default_factory=list)

    # Arbitrary device metadata.
    metadata: dict[str, Any] = Field(default_factory=dict)

    # Timestamps.
    registered_at: datetime = Field(default_factory=get_date)
    last_seen: datetime | None = None

    # Executor identifier, if the device is associated with one.
    executor_id: str | None = None

    # Owner-controlled switches (default off): may OTHER devices / scheduled and agent runs
    # install plugins on, or invoke plugins on, this device? See DeviceManager.set_remote_access.
    allow_remote_install: bool = False
    allow_remote_invoke: bool = False
    # Live log channels (Gate B): lines of files on this device may leave it. Off by default; owner only.
    allow_log_streaming: bool = False
    # Live terminal: the owner may open a shell on this device. Off by default; owner only.
    allow_terminal: bool = False
    # Resource reporting (CPU / memory / battery / network figures). ON by default; the owner can turn it off.
    allow_resource_reporting: bool = True

    def has_capability(self, capability: str) -> bool:
        """Return whether the device exposes a capability."""
        return any(item.name == capability for item in self.capabilities)

    def capability_names(self) -> list[str]:
        """Return capability names."""
        return [item.name for item in self.capabilities]

    def generate_id(self) -> str:
        """Generate a unique device identifier based on its properties."""
        return f"{self.device_type}:{self.platform}:{self.architecture}:{self.name}:{uuid.uuid4()}"

    def is_online(self) -> bool:
        """Return whether the device is considered online."""
        return self.status == DeviceStatus.ONLINE


class DeviceRegistrationInfo(BaseModel):
    """Inner block of a device registration request."""

    name: str
    device_type: DeviceType

    app_version: str
    runtime_version: str

    platform: DevicePlatform
    platform_version: str
    os_version: str

    architecture: DeviceArchitecture
    hostname: str | None = None

    capabilities: list[DeviceCapability] = Field(default_factory=list)

    metadata: dict[str, Any] = Field(default_factory=dict)


class DeviceRegistration(BaseModel):
    """
    Registration payload sent by the app.

    device_id is optional. When the app has previously registered and
    stored a device id, it sends that id back so the backend updates
    the existing row instead of minting a new one on every launch.
    """

    device: DeviceRegistrationInfo

    device_id: str | None = None

    connection_type: str | None = None

    connection_config: dict[str, Any] = Field(default_factory=dict)


class DeviceRegistrationResponse(BaseModel):
    """Response to a device registration request."""

    success: bool
    device_id: str
    device: DeviceInfo
    message: str | None = None
    error: str | None = None
    registered_at: datetime = Field(default_factory=get_date)


class DeviceHeartbeat(BaseModel):
    """Heartbeat sent by a device/executor."""

    device_id: str
    timestamp: datetime = Field(default_factory=get_date)

    status: DeviceStatus = DeviceStatus.ONLINE

    # Optional runtime information.
    metadata: dict[str, Any] = Field(default_factory=dict)


class DeviceFilter(BaseModel):
    """Criteria used to select devices."""

    device_type: DeviceType | None = None
    status: DeviceStatus | None = None

    capability: str | None = None
    platform: str | None = None

    tags: list[str] = Field(default_factory=list)

    metadata: dict[str, Any] = Field(default_factory=dict)
