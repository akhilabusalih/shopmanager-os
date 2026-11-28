"""
ShopManager OS — LocalStorage Migration Repository (MongoDB)
"""

from typing import Any

from backend.modules.backup.repository import BackupRepository


class MigrationRepository:
    def __init__(self, db: Any):
        self.db = db
        self.backup_repo = BackupRepository(db)

    async def is_database_empty(self) -> bool:
        cust_count = await self.db["customers"].estimated_document_count()
        inv_count = await self.db["invoices"].estimated_document_count()
        product_count = await self.db["products"].estimated_document_count()
        return cust_count == 0 and inv_count == 0 and product_count == 0

    async def clear_database(self) -> None:
        await self.backup_repo.clear_database()
