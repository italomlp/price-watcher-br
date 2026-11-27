from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import uvicorn

from price_watcher.config import Settings, load_yaml_config
from price_watcher.engine import PriceWatchEngine
from price_watcher.evaluator import format_brl
from price_watcher.providers.base import build_http_client
from price_watcher.storage import Storage
from price_watcher.web.app import create_app


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    if not verbose:
        # Evita vazar o TELEGRAM_BOT_TOKEN nas URLs registradas pelo httpx em INFO
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)


async def _cmd_check_once(force_discovery: bool) -> int:
    settings = Settings()
    yaml_cfg = load_yaml_config(settings.pw_config_path)
    storage = Storage(settings.pw_db_path)
    storage.seed_watches_from_config(yaml_cfg.watches)
    engine = PriceWatchEngine(settings, yaml_cfg, storage)

    summaries = await engine.check_all_enabled(
        force_discovery=force_discovery, respect_backoff=False
    )
    if not summaries:
        print("Nenhum monitoramento ativo encontrado.")
        return 0
    for s in summaries:
        price = format_brl(s.best_offer.price) if s.best_offer else "—"
        store = s.best_offer.store if s.best_offer else "—"
        print(
            f"Watch #{s.watch_id}: status={s.status.value} preco={price} loja={store} "
            f"ofertas={s.offers_count} alerta={s.alert_sent}"
        )
    return 0


async def _cmd_test_url(url: str) -> int:
    settings = Settings()
    yaml_cfg = load_yaml_config(settings.pw_config_path)
    storage = Storage(settings.pw_db_path)
    engine = PriceWatchEngine(settings, yaml_cfg, storage)

    async with build_http_client(settings.pw_http_timeout_seconds) as client:
        res = await engine.direct_url.fetch_url(client, url, respect_backoff=False)
    print(f"Status: {res.status.value} | Provedor: {res.provider}")
    if res.offers:
        o = res.offers[0]
        print(f"Produto: {o.title}")
        print(f"Preço:   {format_brl(o.price)} | Em estoque: {o.in_stock}")
        print(f"Loja:    {o.store}")
        return 0
    print(f"Detalhe: {res.error_message}")
    return 1


async def _cmd_test_search(query: str, ean: str | None) -> int:
    settings = Settings()
    yaml_cfg = load_yaml_config(settings.pw_config_path)
    storage = Storage(settings.pw_db_path)
    engine = PriceWatchEngine(settings, yaml_cfg, storage)

    async with build_http_client(settings.pw_http_timeout_seconds) as client:
        if settings.searxng_enabled:
            sx = await engine.searxng.discover(client, query, ean=ean)
            print(f"[SearXNG] status={sx.status.value} urls={len(sx.discovered_urls)} snippets={len(sx.offers)}")
            if sx.error_message:
                print(f"  erro: {sx.error_message}")
            for u, title in sx.discovered_urls:
                print(f"  - {title or ''} -> {u}")

        cats = await engine.catalogs.search_all(client, query, ean=ean)
        for c in cats:
            print(f"[{c.provider}] status={c.status.value} ofertas={len(c.offers)}")
            for o in c.offers[:5]:
                print(f"  - {format_brl(o.price)} | {o.title} -> {o.url}")

        if engine.ml_api.enabled:
            ml = await engine.ml_api.search(client, query, ean=ean)
            print(f"[Mercado Livre API] status={ml.status.value} ofertas={len(ml.offers)}")
            for o in ml.offers[:5]:
                print(f"  - {format_brl(o.price)} | {o.title} -> {o.url}")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="price-watcher", description="Price Watcher BR (0 Custo)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("serve", help="Inicia o painel Web, scheduler e bot do Telegram")

    p_check = sub.add_parser("check", help="Executa uma rodada única de verificação")
    p_check.add_argument("--once", action="store_true", default=True)
    p_check.add_argument("--discover", action="store_true", help="Força descoberta via SearXNG")

    p_url = sub.add_parser("test-url", help="Testa a extração de preço em uma URL específica")
    p_url.add_argument("url")

    p_search = sub.add_parser("test-search", help="Testa busca gratuita (SearXNG + Catálogos + ML)")
    p_search.add_argument("query")
    p_search.add_argument("--ean", default=None)

    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    if args.command == "serve":
        settings = Settings()
        app = create_app(settings=settings, start_background=True)
        uvicorn.run(app, host=settings.pw_host, port=settings.pw_port)
        return

    if args.command == "check":
        sys.exit(asyncio.run(_cmd_check_once(force_discovery=args.discover)))

    if args.command == "test-url":
        sys.exit(asyncio.run(_cmd_test_url(args.url)))

    if args.command == "test-search":
        sys.exit(asyncio.run(_cmd_test_search(args.query, args.ean)))


if __name__ == "__main__":
    main()
