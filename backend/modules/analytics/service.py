"""
ShopManager OS — Analytics Service (MongoDB)
"""

from datetime import date, timedelta
import asyncio
from typing import Any, Tuple

from backend.config.settings import get_settings
from backend.monitoring.instrumentation import observe
from backend.modules.analytics.dto import (
    AnalyticsSummaryResponse,
    GSTSummaryResponse,
    SalesTrendItem,
    TopCustomerItem,
    TopProductItem,
)
from backend.modules.analytics.repository import AnalyticsRepository


class AnalyticsService:
    def __init__(self, db: Any):
        self.repository = AnalyticsRepository(db)
        self.db = db

    @observe("performance", "analytics.dashboard")
    async def get_dashboard(self):
        from backend.modules.analytics.dto import DashboardResponse
        from backend.modules.settings.service import SettingsService
        configured, customer_count = await asyncio.gather(SettingsService(self.db).get_settings(), self.repository.count_customers())
        settings = configured.settings
        today, all_time, recent = await asyncio.gather(
            self.get_summary('today', customer_count), self.get_summary('all', customer_count),
            self.repository.get_recent_invoices(8))
        low = 0
        if get_settings().STOCK_TRACKING_ENABLED:
            low = await self.repository.count_low_stock(settings['productDefaults']['lowStockThreshold'])
        shop = {key: settings['shop'][key] for key in ('businessName', 'ownerName')}
        return DashboardResponse(shop=shop, today=today, all_time=all_time, low_stock_count=low,
                                 recent_invoices=recent)

    def _get_date_range(self, period: str) -> Tuple[date, date]:
        from datetime import datetime, timezone, timedelta
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        if period == "today":
            return today, today
        if period == "week":
            return today - timedelta(days=6), today
        if period == "month":
            return today.replace(day=1), today
        if period == "year":
            return today.replace(month=1, day=1), today
        if period == "all":
            return date(2000, 1, 1), today
        return today.replace(day=1), today

    @observe("performance", "analytics.summary")
    async def get_summary(self, period: str, customer_count: int | None = None) -> AnalyticsSummaryResponse:
        start_date, end_date = self._get_date_range(period)
        data = await self.repository.get_summary(start_date, end_date, customer_count)
        return AnalyticsSummaryResponse(**data)

    @observe("performance", "analytics.trend")
    async def get_sales_trend(self, period: str) -> list[SalesTrendItem]:
        start_date, end_date = self._get_date_range(period)
        group_by = "month" if period == "year" else "day"
        data = await self.repository.get_sales_trend(start_date, end_date, group_by)
        return [SalesTrendItem(**item) for item in data]

    async def get_top_products(self, limit: int, period: str = "all") -> list[TopProductItem]:
        start_date, end_date = self._get_date_range(period)
        data = await self.repository.get_top_products(start_date, end_date, limit)
        return [TopProductItem(**item) for item in data]

    async def get_top_customers(self, limit: int, period: str = "all") -> list[TopCustomerItem]:
        start_date, end_date = self._get_date_range(period)
        data = await self.repository.get_top_customers(start_date, end_date, limit)
        return [TopCustomerItem(**item) for item in data]

    @observe("performance", "analytics.gst")
    async def get_gst_summary(
        self, start_date: date | None = None, end_date: date | None = None
    ) -> GSTSummaryResponse:
        if not start_date:
            start_date = date(2000, 1, 1)
        if not end_date:
            end_date = date.today()
        data = await self.repository.get_gst_summary(start_date, end_date)
        return GSTSummaryResponse(**data)
