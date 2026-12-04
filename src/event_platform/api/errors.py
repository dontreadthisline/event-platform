"""接口层：领域异常到 HTTP 状态码的映射。"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..domain.exceptions import DomainError, EventNotFound, InvalidTransition, UnknownEventType


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(UnknownEventType)
    async def _unknown_type(_: Request, exc: UnknownEventType) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(EventNotFound)
    async def _not_found(_: Request, exc: EventNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(InvalidTransition)
    async def _invalid_transition(_: Request, exc: InvalidTransition) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
