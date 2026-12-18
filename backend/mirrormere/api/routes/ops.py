"""Operational hardening endpoints: online VACUUM INTO + zstd backup and catalog health verify."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import BackupResultOut, VerifyHealthOut
from mirrormere.ops.backup import create_online_backup, verify_catalog_health

router = APIRouter(prefix="/api/ops", tags=["ops"])


def _int_setting(raw: str | None, default: int) -> int:
    if raw is None:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


@router.post("/backup", response_model=BackupResultOut)
async def create_backup_endpoint(request: Request) -> BackupResultOut:
    """Execute an online SQLite VACUUM INTO + zstd backup with daily/weekly rotation."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    with db.read_conn() as conn:
        keep_daily = _int_setting(settings_q.get_setting(conn, "backup_keep_daily"), 7)
        keep_weekly = _int_setting(settings_q.get_setting(conn, "backup_keep_weekly"), 4)

    return await asyncio.to_thread(
        create_online_backup,
        db,
        config,
        keep_daily=keep_daily,
        keep_weekly=keep_weekly,
    )


@router.post("/verify", response_model=VerifyHealthOut)
async def verify_health_endpoint(request: Request) -> VerifyHealthOut:
    """Run PRAGMA quick_check, schema version check, orphan proxy & missing variant audit."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    return await asyncio.to_thread(verify_catalog_health, db, config)
