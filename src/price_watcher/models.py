from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class WatchMode(str, Enum):
    SEARCH = "search"
    URL = "url"


class CheckStatus(str, Enum):
    OK = "OK"
    NO_RESULTS = "NO_RESULTS"
    OUT_OF_STOCK = "OUT_OF_STOCK"
    BLOCKED = "BLOCKED"
    PARSE_ERROR = "PARSE_ERROR"
    ERROR = "ERROR"


class CatalogPlatform(str, Enum):
    VTEX = "vtex"
    SHOPIFY = "shopify"
    WOOCOMMERCE = "woocommerce"


class CatalogStoreConfig(BaseModel):
    name: str
    platform: CatalogPlatform
    base_url: str
    enabled: bool = True

    @field_validator("base_url")
    @classmethod
    def strip_trailing_slash(cls, v: str) -> str:
        return v.strip().rstrip("/")


class WatchCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    mode: WatchMode = WatchMode.SEARCH
    query_or_url: str = Field(..., min_length=2, max_length=2048)
    ean: Optional[str] = Field(default=None, max_length=64)
    target_price: Decimal = Field(..., gt=Decimal("0"))
    min_price: Optional[Decimal] = Field(default=None, ge=Decimal("0"))
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    allowed_stores: list[str] = Field(default_factory=list)
    blocked_stores: list[str] = Field(default_factory=list)
    interval_minutes: int = Field(default=10, ge=1, le=1440)
    discovery_interval_minutes: int = Field(default=180, ge=15, le=10080)
    cooldown_hours: int = Field(default=12, ge=1, le=720)
    auto_track_discovered_urls: bool = True
    enabled: bool = True

    @field_validator("ean")
    @classmethod
    def clean_ean(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None

    @field_validator("include_keywords", "exclude_keywords", "allowed_stores", "blocked_stores")
    @classmethod
    def clean_str_list(cls, v: list[str]) -> list[str]:
        return [item.strip() for item in v if item and item.strip()]


class WatchItem(WatchCreate):
    id: int
    last_checked_at: Optional[datetime] = None
    last_discovered_at: Optional[datetime] = None
    last_price: Optional[Decimal] = None
    last_store: Optional[str] = None
    last_url: Optional[str] = None
    last_status: Optional[CheckStatus] = None
    last_error: Optional[str] = None
    lowest_price: Optional[Decimal] = None
    created_at: datetime = Field(default_factory=utcnow)


class DiscoveredUrl(BaseModel):
    id: int
    watch_id: int
    url: str
    domain: str
    title: Optional[str] = None
    enabled: bool = True
    pinned: bool = False
    last_price: Optional[Decimal] = None
    last_status: Optional[CheckStatus] = None
    last_checked_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class Offer(BaseModel):
    title: str
    price: Decimal
    store: str
    url: str
    in_stock: bool = True
    provider: str = "direct_url"
    is_snippet_hint: bool = False
    raw_currency: str = "BRL"


class ProviderFetchResult(BaseModel):
    status: CheckStatus
    offers: list[Offer] = Field(default_factory=list)
    discovered_urls: list[tuple[str, Optional[str]]] = Field(default_factory=list)
    error_message: Optional[str] = None
    provider: str = "unknown"
    domain: Optional[str] = None


class SnapshotRecord(BaseModel):
    id: int
    watch_id: int
    price: Optional[Decimal] = None
    store: Optional[str] = None
    title: Optional[str] = None
    url: Optional[str] = None
    provider: str
    status: CheckStatus
    in_stock: bool = True
    error_message: Optional[str] = None
    checked_at: datetime


class AlertRecord(BaseModel):
    id: int
    watch_id: int
    alert_type: str
    price: Optional[Decimal] = None
    store: Optional[str] = None
    url: Optional[str] = None
    message: str
    sent_at: datetime


class DomainHealth(BaseModel):
    domain: str
    consecutive_failures: int = 0
    last_status: CheckStatus = CheckStatus.OK
    last_error: Optional[str] = None
    backoff_until: Optional[datetime] = None
    updated_at: datetime = Field(default_factory=utcnow)
