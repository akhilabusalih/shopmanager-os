"""
ShopManager OS — Analytics DTOs
"""

from datetime import datetime
from typing import List
from pydantic import BaseModel


class AnalyticsSummaryResponse(BaseModel):
    total_revenue: float
    total_invoices: int
    customer_count: int
    average_invoice_value: float
    total_gst_collected: float


class SalesTrendItem(BaseModel):
    date: str
    revenue: float
    invoice_count: int


class TopProductItem(BaseModel):
    product_name: str
    quantity_sold: int
    revenue: float
    original_taxable: float = 0
    estimated_lines: int = 0


class TopCustomerItem(BaseModel):
    customer_name: str
    invoice_count: int
    total_spent: float


class GSTSummaryResponse(BaseModel):
    taxable_value: float
    cgst: float
    sgst: float
    igst: float
    total_gst: float


class RecentInvoiceSummary(BaseModel):
    id: str
    invoice_no: str
    invoice_date: datetime
    customer_name: str
    total: float
    status: str


class DashboardResponse(BaseModel):
    shop: dict
    today: AnalyticsSummaryResponse
    all_time: AnalyticsSummaryResponse
    low_stock_count: int
    recent_invoices: list[RecentInvoiceSummary]
