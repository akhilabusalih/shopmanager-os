"""
ShopManager OS — Analytics Controller (MongoDB)
"""

from datetime import date
from typing import Any, List

from fastapi import Depends, Query

from backend.config.database import get_db
from backend.modules.analytics.dto import (
    AnalyticsSummaryResponse,
    GSTSummaryResponse,
    SalesTrendItem,
    TopCustomerItem,
    TopProductItem,
)
from backend.modules.analytics.service import AnalyticsService


def get_analytics_service(db: Any = Depends(get_db)) -> AnalyticsService:
    return AnalyticsService(db)


class AnalyticsController:
    @staticmethod
    async def get_dashboard(service: AnalyticsService = Depends(get_analytics_service)):
        return await service.get_dashboard()

    @staticmethod
    async def get_summary(
        period: str = Query("month", description="today|week|month|year|all"),
        service: AnalyticsService = Depends(get_analytics_service),
    ) -> AnalyticsSummaryResponse:
        return await service.get_summary(period)

    @staticmethod
    async def get_sales_trend(
        period: str = Query("month", description="week|month|year"),
        service: AnalyticsService = Depends(get_analytics_service),
    ) -> List[SalesTrendItem]:
        return await service.get_sales_trend(period)

    @staticmethod
    async def get_top_products(
        period: str = Query("all"),
        limit: int = Query(10, ge=1, le=100, description="Number of products to return"),
        service: AnalyticsService = Depends(get_analytics_service),
    ) -> List[TopProductItem]:
        return await service.get_top_products(limit, period)

    @staticmethod
    async def get_top_customers(
        period: str = Query("all"),
        limit: int = Query(10, ge=1, le=100, description="Number of customers to return"),
        service: AnalyticsService = Depends(get_analytics_service),
    ) -> List[TopCustomerItem]:
        return await service.get_top_customers(limit, period)

    @staticmethod
    async def get_gst_summary(
        period: str = Query("all"),
        start_date: date | None = Query(None, description="Start date YYYY-MM-DD"),
        end_date: date | None = Query(None, description="End date YYYY-MM-DD"),
        service: AnalyticsService = Depends(get_analytics_service),
    ) -> GSTSummaryResponse:
        if start_date is None and end_date is None:
            start_date, end_date = service._get_date_range(period)
        return await service.get_gst_summary(start_date, end_date)
