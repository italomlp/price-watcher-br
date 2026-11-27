from decimal import Decimal

from price_watcher.models import Offer, WatchItem, WatchMode
from price_watcher.parser import matches_filters


def _make_watch(**overrides) -> WatchItem:
    defaults = dict(
        id=1,
        name="iPhone 15 128GB",
        mode=WatchMode.SEARCH,
        query_or_url="iPhone 15 128GB",
        target_price=Decimal("4200.00"),
        min_price=Decimal("3000.00"),
        include_keywords=["128gb"],
        exclude_keywords=["capa", "película", "usado", "vitrine"],
        allowed_stores=[],
        blocked_stores=["lojasuspeita"],
    )
    defaults.update(overrides)
    return WatchItem(**defaults)


def test_filters_reject_cheap_accessories_and_excluded_accents():
    watch = _make_watch()

    # Película com acento/sem acento e preço abaixo do mínimo
    pelicula = Offer(
        title="Pelicula de Vidro iPhone 15 128GB",
        price=Decimal("29.90"),
        store="amazon.com.br",
        url="https://www.amazon.com.br/dp/1",
    )
    assert matches_filters(pelicula, watch) is False

    # Produto usado mesmo dentro da faixa de preço
    usado = Offer(
        title="iPhone 15 128GB Seminovo Usado",
        price=Decimal("3400.00"),
        store="mercadolivre.com.br",
        url="https://www.mercadolivre.com.br/p/1",
    )
    assert matches_filters(usado, watch) is False

    # Loja bloqueada
    blocked = Offer(
        title="Apple iPhone 15 128GB Preto",
        price=Decimal("3999.00"),
        store="LojaSuspeita",
        url="https://lojasuspeita.com.br/iphone",
    )
    assert matches_filters(blocked, watch) is False

    # Falta palavra obrigatória
    missing_kw = Offer(
        title="Apple iPhone 15 256GB Preto",
        price=Decimal("4100.00"),
        store="kabum.com.br",
        url="https://www.kabum.com.br/produto/1",
    )
    assert matches_filters(missing_kw, watch) is False

    # Oferta válida
    valid = Offer(
        title="Smartphone Apple iPhone 15 128GB Preto Lacrado",
        price=Decimal("4099.00"),
        store="amazon.com.br",
        url="https://www.amazon.com.br/dp/B0CH",
    )
    assert matches_filters(valid, watch) is True


def test_filters_allowed_stores():
    watch = _make_watch(allowed_stores=["kabum", "amazon"])
    ok_offer = Offer(
        title="Apple iPhone 15 128GB",
        price=Decimal("4100.00"),
        store="kabum.com.br",
        url="https://www.kabum.com.br/produto/1",
    )
    other_store = Offer(
        title="Apple iPhone 15 128GB",
        price=Decimal("4100.00"),
        store="outraloja.com.br",
        url="https://www.outraloja.com.br/p/1",
    )
    assert matches_filters(ok_offer, watch) is True
    assert matches_filters(other_store, watch) is False
