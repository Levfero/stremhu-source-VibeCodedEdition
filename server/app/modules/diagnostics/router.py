import dataclasses
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.common.log_buffer import LOG_BUFFER_CAPACITY, log_buffer
from app.config import show_internal_routes
from app.modules.auth.dependencies import SessionGuard
from app.modules.diagnostics.schemas import (
    DiagnosticsStateResponse,
    DiagnosticsUpdateRequest,
    LogEntryResponse,
    LogLevel,
    LogListResponse,
)
from app.modules.diagnostics.service import diagnostics_service
from app.modules.roles.constants import UserRoleKey
from app.modules.users.models import UserModel

router = APIRouter(prefix="/diagnostics", tags=["Diagnostics"])

AdminUser = Annotated[UserModel, Depends(SessionGuard([UserRoleKey.ADMIN]))]


@router.get("/logs", response_model=LogListResponse, include_in_schema=show_internal_routes())
def get_logs(
    _: AdminUser,
    after: Annotated[int, Query(ge=0)] = 0,
    min_level: Annotated[LogLevel, Query()] = LogLevel.DEBUG,
    limit: Annotated[int, Query(ge=1, le=LOG_BUFFER_CAPACITY)] = LOG_BUFFER_CAPACITY,
) -> LogListResponse:
    entries = log_buffer.entries(after=after, min_level=logging.getLevelNamesMapping()[min_level], limit=limit)
    return LogListResponse(
        entries=[LogEntryResponse(**{k: v for k, v in dataclasses.asdict(e).items() if k != "level_no"}) for e in entries],
        last_seq=log_buffer.last_seq(),
        capacity=log_buffer.capacity,
    )


@router.get("/state", response_model=DiagnosticsStateResponse, include_in_schema=show_internal_routes())
async def get_state(_: AdminUser) -> DiagnosticsStateResponse:
    return DiagnosticsStateResponse(**dataclasses.asdict(diagnostics_service.state()))


@router.put("/state", response_model=DiagnosticsStateResponse, include_in_schema=show_internal_routes())
async def update_state(_: AdminUser, payload: DiagnosticsUpdateRequest) -> DiagnosticsStateResponse:
    state = (
        diagnostics_service.enable(verbose_logging=payload.verbose_logging)
        if payload.enabled
        else diagnostics_service.disable()
    )
    return DiagnosticsStateResponse(**dataclasses.asdict(state))
