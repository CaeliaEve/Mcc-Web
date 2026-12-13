"""Modular aiohttp route registration packages for MCC-web."""

from __future__ import annotations

from aiohttp import web

from ..context import AppContext
from . import auth, gtnh, instances, ops, ws


def register_all_routes(app: web.Application, ctx: AppContext) -> None:
    ops.register_routes(app, ctx)
    auth.register_routes(app, ctx)
    instances.register_routes(app, ctx)
    gtnh.register_routes(app, ctx)
    ws.register_routes(app, ctx)


__all__ = [
    "auth",
    "gtnh",
    "instances",
    "ops",
    "register_all_routes",
    "ws",
]
