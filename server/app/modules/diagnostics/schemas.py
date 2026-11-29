import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.common.log_buffer import LOG_BUFFER_CAPACITY


class _CamelModel(BaseModel):
    model_config = ConfigDict(validate_by_name=True, alias_generator=to_camel)


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class LogEntryResponse(_CamelModel):
    seq: int
    time: datetime.datetime
    level: str
    logger: str
    message: str
    exception: str | None = None


class LogListResponse(_CamelModel):
    entries: list[LogEntryResponse]
    last_seq: int
    capacity: int = LOG_BUFFER_CAPACITY


class DiagnosticsStateResponse(_CamelModel):
    enabled: bool
    verbose_logging: bool
    threshold_ms: int
    expires_at: datetime.datetime | None = None
    stalls_detected: int
    max_stall_ms: float | None = None
    gc_pauses_detected: int
    max_gc_pause_ms: float | None = None
    suppressed_reports: int


class DiagnosticsUpdateRequest(_CamelModel):
    enabled: bool
    verbose_logging: bool = False
