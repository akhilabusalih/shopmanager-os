"""
ShopManager OS — LocalStorage Migration Controller (MongoDB)
"""

from typing import Any

from fastapi import Depends, Query

from backend.config.database import get_db
from backend.modules.migration.dto import MigrationPayload, MigrationReport
from backend.modules.migration.service import MigrationService


def get_migration_service(db: Any = Depends(get_db)) -> MigrationService:
    return MigrationService(db)


class MigrationController:
    @staticmethod
    async def import_localstorage(
        payload: MigrationPayload,
        force: bool = Query(False, description="Set to true to clear existing DB first"),
        service: MigrationService = Depends(get_migration_service),
    ) -> MigrationReport:
        return await service.run_migration(payload, force)
