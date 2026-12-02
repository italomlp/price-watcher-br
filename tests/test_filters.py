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


def test_filters_enforce_variant_counts_and_reject_kits_for_search_watch():
    watch_50 = _make_watch(
        name="Fralda Pom Pom XXG 50",
        query_or_url="Pom Pom XXG 50",
        target_price=Decimal("65.00"),
        min_price=None,
        include_keywords=[],
        exclude_keywords=[],
        blocked_stores=[],
    )

    ok_50 = Offer(
        title="Fralda Pom Pom Protek XXG 50 Unidades",
        price=Decimal("62.90"),
        store="drogasil.com.br",
        url="https://www.drogasil.com.br/fralda-pom-pom-xxg-50",
    )
    wrong_30 = Offer(
        title="Fralda Pom Pom Protek XXG 30 Unidades",
        price=Decimal("39.90"),
        store="drogasil.com.br",
        url="https://www.drogasil.com.br/fralda-pom-pom-xxg-30",
    )
    wrong_18 = Offer(
        title="Fralda Pom Pom Protek XXG 18 Unidades",
        price=Decimal("25.90"),
        store="drogasil.com.br",
        url="https://www.drogasil.com.br/fralda-pom-pom-xxg-18",
    )
    kit_2 = Offer(
        title="Kit 2 Pacotes Fralda Pom Pom Protek XXG 50 Unidades",
        price=Decimal("119.90"),
        store="amazon.com.br",
        url="https://www.amazon.com.br/dp/B09KIT1234",
    )

    assert matches_filters(ok_50, watch_50) is True
    assert matches_filters(wrong_30, watch_50) is False
    assert matches_filters(wrong_18, watch_50) is False
    assert matches_filters(kit_2, watch_50) is False


def test_filters_url_mode_does_not_reject_by_query_string():
    watch_url = _make_watch(
        name="Produto URL",
        mode=WatchMode.URL,
        query_or_url="https://www.kabum.com.br/produto/380745/ssd",
        target_price=Decimal("350.00"),
        min_price=None,
        include_keywords=[],
        exclude_keywords=[],
        blocked_stores=[],
    )
    offer = Offer(
        title="SSD Kingston NV2 1TB",
        price=Decimal("320.00"),
        store="kabum.com.br",
        url="https://www.kabum.com.br/produto/380745/ssd",
    )
    assert matches_filters(offer, watch_url) is True
