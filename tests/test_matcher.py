from price_watcher.matcher import (
    build_variant_quoted_query,
    extract_product_spec,
    extract_url_slug_text,
    has_spec_conflict,
    matches_product_query,
)


def test_diaper_query_without_unidades_matches_50_and_rejects_30_and_18():
    query = "Pom Pom XXG 50"

    # Variações válidas de 50 unidades
    assert matches_product_query(query, "Fralda Pom Pom Protek Proteção de Mãe XXG 50 Unidades")
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG 50un")
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG c/ 50")
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG c/50")
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG Pct 50")
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG 50 Fraldas")
    assert matches_product_query(query, "Fralda Pom Pom XXG 50")
    # Faixa de peso na embalagem (14 a 18 kg) não deve ser confundida com 18 unidades
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG (14 a 18 kg) 50 Unidades")
    # Parcelamento em 3x sem juros não deve ser confundido com kit
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG 50 Unidades em até 3x sem juros")

    # Variações inválidas de quantidade
    assert not matches_product_query(query, "Fralda Pom Pom Protek XXG 30 Unidades")
    assert not matches_product_query(query, "Fralda Pom Pom Protek XXG 18 Unidades")
    assert not matches_product_query(query, "Fralda Pom Pom Protek XXG 30un")
    assert not matches_product_query(query, "Fralda Pom Pom Protek XXG 150 Unidades")
    # Preço R$ 50,00 não pode fazer 30 unidades parecer 50
    assert not matches_product_query(
        query,
        "Fralda Pom Pom Protek XXG 30 Unidades — Por R$ 50,00",
    )
    # ID numérico na URL contendo 50 não pode fazer 30 unidades parecer 50
    assert not matches_product_query(
        query,
        "Fralda Pom Pom Protek XXG 30 Unidades",
        url="https://www.magazineluiza.com.br/fralda-pom-pom-xxg-30-unidades/p/5012345/",
    )
    assert not matches_product_query(
        query,
        "Fralda Pom Pom Protek XXG 30 Unidades",
        url="https://www.lojax.com.br/produto/50/fralda-pom-pom-xxg-30-unidades",
    )
    # Combo com outra contagem misturada
    assert not matches_product_query(
        query,
        "Fralda Pom Pom Protek XXG 30 Unidades + Lenço Umedecido 50 Unidades",
    )


def test_diaper_query_30_rejects_50_and_18():
    query = "Pom Pom XXG 30"

    assert matches_product_query(query, "Fralda Pom Pom Protek XXG 30 Unidades")
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG 30un")
    assert matches_product_query(query, "Fralda Pom Pom Protek XXG c/30")
    assert not matches_product_query(query, "Fralda Pom Pom Protek XXG 50 Unidades")
    assert not matches_product_query(query, "Fralda Pom Pom Protek XXG 18 Unidades")


def test_diaper_query_with_unidades_matches_short_titles_too():
    query = "fraldas Pom Pom XXG 50 unidades"

    assert matches_product_query(query, "Fralda Pom Pom Protek XXG c/ 50")
    assert matches_product_query(query, "Fralda Pom Pom XXG 50")
    assert not matches_product_query(query, "Fralda Pom Pom Protek XXG 30 Unidades")
    assert not matches_product_query(query, "Fralda Pampers Confort Sec XXG 50 Unidades")


def test_kits_and_multipacks_rejected_automatically_unless_requested():
    single_query = "Pom Pom XXG 50"

    assert not matches_product_query(single_query, "Kit 2 Pacotes Fralda Pom Pom XXG 50 Unidades")
    assert not matches_product_query(single_query, "Fralda Pom Pom XXG 2x50 Unidades")
    assert not matches_product_query(single_query, "Combo 3 Fraldas Pom Pom XXG 50un")
    assert not matches_product_query(single_query, "Fralda Pom Pom XXG 50 Unidades Leve 3 Pague 2")
    assert not matches_product_query(single_query, "Fardo Fralda Pom Pom XXG 50 Unidades")
    assert not matches_product_query(single_query, "2 Pacotes Fralda Pom Pom XXG 50 Unidades")

    # Quando o usuário pede explicitamente um kit de 2, aceita Kit 2 e rejeita Kit 3 ou unitário
    kit_query = "Kit 2 Pom Pom XXG 50"
    assert matches_product_query(kit_query, "Kit 2 Pacotes Fralda Pom Pom XXG 50 Unidades")
    assert matches_product_query(kit_query, "Fralda Pom Pom XXG 2x50 Unidades")
    assert not matches_product_query(kit_query, "Kit 3 Pacotes Fralda Pom Pom XXG 50 Unidades")
    assert not matches_product_query(kit_query, "Fralda Pom Pom XXG 50 Unidades")


def test_size_word_boundaries_and_single_letter_context():
    assert not matches_product_query("Pom Pom XXG 50", "Fralda Pom Pom Protek XG 50 Unidades")
    assert not matches_product_query("Pom Pom XXG 50", "Fralda Pom Pom Protek G 50 Unidades")
    assert not matches_product_query("Pom Pom XXG 50", "Fralda Pom Pom Protek GG 50 Unidades")
    assert not matches_product_query("Pom Pom XG 50", "Fralda Pom Pom Protek XXG 50 Unidades")
    assert matches_product_query("Fralda Pom Pom G 50", "Fralda Pom Pom Protek G 50 Unidades")
    assert not matches_product_query("Fralda Pom Pom G 50", "Fralda Pom Pom Protek M 50 Unidades")
    assert not matches_product_query("Fralda Pom Pom G 50", "Fralda Pom Pom Protek GG 50 Unidades")

    # Não deve confundir G/M em produtos de tecnologia
    assert matches_product_query("Mouse Logitech G Pro", "Mouse Gamer Sem Fio Logitech G Pro")
    assert matches_product_query("SSD Kingston NV2 1TB", "SSD Kingston NV2 1TB M.2 2280 NVMe")
    assert extract_product_spec("Mouse Logitech G Pro").sizes == set()


def test_tech_and_physical_measurements_and_non_kits():
    assert matches_product_query("iPhone 15 128GB", "Smartphone Apple iPhone 15 128GB Preto")
    assert not matches_product_query("iPhone 15 128GB", "Smartphone Apple iPhone 15 256GB Preto")
    assert not matches_product_query("iPhone 15 128GB", "Smartphone Apple iPhone 14 128GB Preto")

    assert matches_product_query("SSD Kingston NV2 1TB", "SSD Kingston NV2 1TB")
    assert not matches_product_query("SSD Kingston NV2 1TB", "SSD Kingston NV2 500GB")

    assert matches_product_query("Shampoo 500ml", "Shampoo Infantil Suave 500ml")
    assert not matches_product_query("Shampoo 500ml", "Shampoo Infantil Suave 1L")

    assert matches_product_query("Air Fryer 110v", "Air Fryer 127V 4L")
    assert matches_product_query("Air Fryer 220v", "Air Fryer Bivolt 4L")
    assert not matches_product_query("Air Fryer 110v", "Air Fryer 220V 4L")

    # "4 em 1" e "PlayStation 5" não devem ser tratados como kits
    assert matches_product_query(
        "kitchen art KAF16A",
        "Air Fryer Kitchen Art 16l 4 Em 1 Espeto Rotisserie Kaf16a",
    )
    assert matches_product_query("PlayStation 5 Slim", "Console PlayStation 5 Slim Digital 1TB")
    assert not matches_product_query("PlayStation 5 Slim", "Console PlayStation 4 Slim 1TB")


def test_url_slug_helper_and_variant_quoted_query_and_conflict():
    slug = extract_url_slug_text(
        "https://www.amazon.com.br/Fralda-Pom-Pom-Protek-XXG-50-Unidades/dp/B09ABC1234?tag=30"
    )
    assert "xxg" in slug and "50" in slug and "30" not in slug and "b09abc1234" not in slug

    assert build_variant_quoted_query("Pom Pom XXG 50") == 'Pom Pom "XXG" "50"'
    assert has_spec_conflict("Pom Pom XXG 50", "Fralda Pom Pom Protek XXG 30 Unidades") is True
    assert has_spec_conflict("Pom Pom XXG 50", "Kit 2 Fraldas Pom Pom XXG 50") is True
    assert has_spec_conflict("Pom Pom XXG 50", "Fralda Pom Pom Protek...") is False
