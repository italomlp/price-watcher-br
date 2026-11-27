from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from price_watcher.models import CatalogStoreConfig, WatchCreate

DEFAULT_PRIORITY_DOMAINS: list[str] = [
    "amazon.com.br",
    "mercadolivre.com.br",
    "kabum.com.br",
    "pichau.com.br",
    "terabyteshop.com.br",
    "magazineluiza.com.br",
    "casasbahia.com.br",
    "fastshop.com.br",
    "kalunga.com.br",
    "carrefour.com.br",
]

DEFAULT_DOMAIN_SELECTORS: dict[str, list[str]] = {
    "kabum.com.br": ["h4.finalPrice", "[class*='finalPrice']"],
    "pichau.com.br": ["[class*='price_vista']"],
    "terabyteshop.com.br": ["#valVista", ".prod-new-price span"],
    "amazon.com.br": [
        "#corePriceDisplay_desktop_feature_div .a-offscreen",
        "#corePrice_feature_div .a-offscreen",
        ".apexPriceToPay .a-offscreen",
        "#price_inside_buybox",
        "#priceblock_ourprice",
        "#priceblock_dealprice",
        "[data-a-color='price'] .a-offscreen",
        ".a-price .a-offscreen",
    ],
    "mercadolivre.com.br": [
        "meta[itemprop='price']",
        ".ui-pdp-price__second-line .andes-money-amount__fraction",
    ],
    "magazineluiza.com.br": ["[data-testid='price-value']"],
    "casasbahia.com.br": ["#product-price", "[data-testid='product-price-value']"],
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    pw_host: str = "0.0.0.0"
    pw_port: int = 8095
    pw_db_path: str = "data/prices.db"
    pw_config_path: str = "config.yaml"

    searxng_url: str = "http://searxng:8080"
    searxng_enabled: bool = True

    pw_default_interval_minutes: int = 10
    pw_default_discovery_interval_minutes: int = 180
    pw_default_cooldown_hours: int = 12
    pw_jitter_ratio: float = 0.15
    pw_scheduler_enabled: bool = True
    pw_http_timeout_seconds: float = 20.0
    pw_max_discovered_urls_per_watch: int = 15

    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    telegram_bot_polling: bool = True

    ntfy_url: Optional[str] = None
    ntfy_topic: Optional[str] = None
    ntfy_token: Optional[str] = None

    discord_webhook_url: Optional[str] = None

    ml_access_token: Optional[str] = None
    ml_client_id: Optional[str] = None
    ml_client_secret: Optional[str] = None
    ml_refresh_token: Optional[str] = None

    @field_validator(
        "telegram_bot_token",
        "telegram_chat_id",
        "ntfy_url",
        "ntfy_topic",
        "ntfy_token",
        "discord_webhook_url",
        "ml_access_token",
        "ml_client_id",
        "ml_client_secret",
        "ml_refresh_token",
        mode="before",
    )
    @classmethod
    def _strip_optional_str(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def ntfy_configured(self) -> bool:
        return bool(self.ntfy_url and self.ntfy_topic)

    @property
    def discord_configured(self) -> bool:
        return bool(self.discord_webhook_url)

    @property
    def ml_configured(self) -> bool:
        return bool(
            self.ml_access_token
            or (self.ml_client_id and self.ml_client_secret and self.ml_refresh_token)
        )


class YamlAppConfig(BaseModel):
    priority_domains: list[str] = Field(default_factory=lambda: list(DEFAULT_PRIORITY_DOMAINS))
    catalog_stores: list[CatalogStoreConfig] = Field(default_factory=list)
    domain_selectors: dict[str, list[str]] = Field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_DOMAIN_SELECTORS.items()}
    )
    watches: list[WatchCreate] = Field(default_factory=list)


def _find_default_template() -> Optional[Path]:
    candidates = [
        Path("/app/config.example.yaml"),
        Path(__file__).resolve().parents[2] / "config.example.yaml",
        Path("config.example.yaml"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def ensure_default_config(
    path: str | Path,
    template_path: Optional[str | Path] = None,
) -> bool:
    """Cria config.yaml padrão na primeira inicialização (ideal para CasaOS sem SSH).

    Retorna True se o arquivo foi criado agora, False se já existia ou não pôde ser gravado.
    """
    cfg_path = Path(path)
    if cfg_path.exists():
        return False

    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        src = Path(template_path) if template_path else _find_default_template()
        if src and src.is_file():
            cfg_path.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            fallback = YamlAppConfig().model_dump(mode="json")
            cfg_path.write_text(
                yaml.safe_dump(fallback, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
        return True
    except OSError:
        # Ex.: volume montado como read-only (:ro)
        return False


def load_yaml_config(path: str | Path, create_if_missing: bool = False) -> YamlAppConfig:
    if create_if_missing:
        ensure_default_config(path)
    cfg_path = Path(path)
    if not cfg_path.exists():
        return YamlAppConfig()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return YamlAppConfig()
    merged_selectors = {k: list(v) for k, v in DEFAULT_DOMAIN_SELECTORS.items()}
    for domain, selectors in (raw.get("domain_selectors") or {}).items():
        if isinstance(selectors, list):
            merged_selectors[domain.lower()] = [str(s) for s in selectors]
    raw["domain_selectors"] = merged_selectors
    return YamlAppConfig.model_validate(raw)
