"""Admin Backups (PAI-API-008): list, "Back up now", the schedule, download and delete.

Admin only. There is no restore route on purpose: restoring replaces every account and setting, so it is done with
``pai-restore-backup`` on the server with the backend stopped. Downloads and every change are audited.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from pai.api.dependencies import get_current_admin
from pai.app_context import PAIAppContext, get_app_context
from pai.backups.models import BackupList, BackupRecord, BackupTrigger, ScheduleChange
from pai.backups.service import BackupError, BackupService
from pai.config.models.backups import BackupsConfig

router = APIRouter(prefix="/admin/backups", tags=["admin"], dependencies=[Depends(get_current_admin)])

# ``python -m`` works in a container whose image predates the ``pai-restore-backup`` entry point too.
RESTORE_COMMAND = (
    "docker compose stop pai-backend && docker compose run --rm --no-deps pai-backend "
    "python -m pai.backups.restore {directory}/<file>.tar.gz"
)
_settings_lock = asyncio.Lock()


def _service(context: PAIAppContext) -> BackupService:
    svc: BackupService | None = getattr(context, "backups", None)
    if svc is None:
        raise HTTPException(status_code=404, detail="backups are not available on this server")
    return svc


def _audit(context: PAIAppContext, admin_id: str, action: str, **fields: Any) -> None:
    if context.admin is not None:
        context.admin.audit(admin_id, action, **fields)


def _listing(svc: BackupService) -> BackupList:
    cfg = svc.config
    return BackupList(
        enabled=cfg.enabled,
        schedule=cfg.schedule.value,
        at=cfg.at,
        weekday=cfg.weekday,
        keep_last=cfg.keep_last,
        include_files=cfg.include_files,
        directory=str(svc.directory),
        next_run=svc.next_run(),
        running=svc.running,
        backups=svc.records(),
        restore_command=RESTORE_COMMAND.format(directory=svc.directory),
    )


@router.get("", response_model=BackupList)
async def list_backups(context: PAIAppContext = Depends(get_app_context)) -> BackupList:
    """The schedule, every recorded run (newest first) and the restore command."""
    return _listing(_service(context))


@router.post("", response_model=BackupRecord)
async def back_up_now(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> BackupRecord:
    """Run a backup now and wait for it (409 while another one runs). A failed run is returned, not raised."""
    svc = _service(context)
    try:
        rec = await svc.create(BackupTrigger.MANUAL, started_by=admin_id)
    except BackupError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    _audit(context, admin_id, "backup_create", backup_id=rec.id, outcome=rec.status.value)
    return rec


@router.get("/{backup_id}/download")
async def download_backup(
    backup_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> FileResponse:
    """The archive of a finished backup. The id is checked against the list; a path is never taken from the request."""
    svc = _service(context)
    try:
        path = svc.archive_path(backup_id)
    except BackupError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    _audit(context, admin_id, "backup_download", backup_id=backup_id)
    return FileResponse(path, media_type="application/gzip", filename=path.name)


@router.delete("/{backup_id}")
async def delete_backup(
    backup_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, bool]:
    """Delete a backup and its archive."""
    svc = _service(context)
    try:
        svc.delete(backup_id)
    except BackupError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    _audit(context, admin_id, "backup_delete", backup_id=backup_id)
    return {"ok": True}


@router.put("/schedule", response_model=BackupList)
async def update_schedule(
    body: ScheduleChange, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> BackupList:
    """Save the Schedule card to overrides.yaml (validated with the real Config) and apply it to the running server."""
    from pai.config import settings_admin as S
    from pai.config.app import Config

    svc = _service(context)
    changes = {f"backups.{k}": v for k, v in body.model_dump(exclude_none=True).items()}
    if not changes:
        return _listing(svc)
    async with _settings_lock:
        base = S.load_base(context.settings_base_path)
        old = S.load_yaml_dict(context.settings_overrides_path)
        try:
            new = S.apply_changes(Config, Config.model_json_schema(), base, old, changes)
        except S.SettingsError as exc:
            raise HTTPException(status_code=exc.status, detail={"message": str(exc), "errors": exc.errors}) from exc
        try:
            S.write_overrides(context.settings_overrides_path, new)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"could not save settings: {exc}") from exc
    # apply_changes validated the whole configuration; the running service takes just this section
    merged = BackupsConfig.model_validate({**svc.config.model_dump(), **body.model_dump(exclude_none=True)})
    svc.update_config(merged)
    running = context.running_settings
    if isinstance(running, dict):
        running["backups"] = merged.model_dump(mode="json")
    _audit(context, admin_id, "backup_schedule", set=",".join(sorted(changes)))
    return _listing(svc)
