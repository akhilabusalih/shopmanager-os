"""
ShopManager OS — Backup Controller (MongoDB)
"""

import json
from datetime import datetime
from typing import Any

from fastapi import Depends, UploadFile
from fastapi.responses import Response

from backend.config.database import get_db
from backend.modules.backup.service import BackupService
from backend.shared.exceptions.app_exceptions import BadRequestException


def get_backup_service(db: Any = Depends(get_db)) -> BackupService:
    return BackupService(db)


class BackupController:
    @staticmethod
    async def export_backup(
        service: BackupService = Depends(get_backup_service),
    ) -> Response:
        backup_data = await service.create_backup()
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
    ) -> dict:
        if not file.filename or not file.filename.endswith(".json"):
            raise BadRequestException("Invalid file format. Please upload a JSON backup file.")

        content = await file.read()
        try:
            json_str = content.decode("utf-8")
        except UnicodeDecodeError:
            raise BadRequestException("Invalid file encoding. Must be UTF-8 JSON.")

        await service.restore_backup(json_str)
        return {"status": "success", "message": "Database restored successfully"}
