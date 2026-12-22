"""
ShopManager OS — Backup Controller (MongoDB)
"""

import json
from datetime import datetime
from typing import Any

from fastapi import Depends, UploadFile
from fastapi.responses import Response

from backend.config.database import get_db
from backend.config.settings import get_settings
from backend.modules.backup.service import BackupService
from backend.modules.billing.checkout import OWNER_ROLES
from backend.shared.exceptions.app_exceptions import AppException, BadRequestException
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user


def get_backup_service(db: Any = Depends(get_db)) -> BackupService:
    return BackupService(db)


class BackupController:
    @staticmethod
    async def export_backup(
        service: BackupService = Depends(get_backup_service),
        actor: AuthenticatedUser = Depends(get_current_user),
    ) -> Response:
        backup_data = await service.create_backup()
        if backup_data["metadata"]["backup_version"] == "3.0" and actor.role not in OWNER_ROLES:
            raise AppException("A billing administrator must export backups containing billing revisions.", status_code=403)
        json_str = json.dumps(backup_data)
        filename = f"shopmanager_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        return Response(
            content=json_str,
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    @staticmethod
    async def import_backup(
        file: UploadFile,
        service: BackupService = Depends(get_backup_service),
        actor: AuthenticatedUser = Depends(get_current_user),
    ) -> dict:
        if not file.filename or not file.filename.endswith(".json"):
            raise BadRequestException("Invalid file format. Please upload a JSON backup file.")

        content = await file.read()
        try:
            json_str = content.decode("utf-8")
        except UnicodeDecodeError:
            raise BadRequestException("Invalid file encoding. Must be UTF-8 JSON.")

        await service.restore_backup(json_str, allow_versioned=actor.role in OWNER_ROLES,
                                     allow_legacy_replacement=get_settings().ENVIRONMENT != "production")
        return {"status": "success", "message": "Database restored successfully"}
