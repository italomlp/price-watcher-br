from decimal import Decimal

from price_watcher.parser import (
    extract_from_html,
    extract_prices_from_snippet,
    parse_brl_price,
)


def test_parse_brl_price_formats():
    assert parse_brl_price("R$ 1.299,90") == Decimal("1299.90")
    assert parse_brl_price("R$\xa02.499,00 no Pix") == Decimal("2499.00")
    assert parse_brl_price("R$ 899") == Decimal("899.00")
    assert parse_brl_price("12.345,67") == Decimal("12345.67")
    assert parse_brl_price("1299.90") == Decimal("1299.90")
    assert parse_brl_price(3499.5) == Decimal("3499.50")
    assert parse_brl_price("1.299") == Decimal("1299.00")
    assert parse_brl_price("") is None
    assert parse_brl_price("sem preço") is None
    assert parse_brl_price(0) is None


def test_extract_prices_from_snippet():
    snippet = "Console PS5 Slim em oferta de R$ 3.599,00 por R$ 2.899,90 à vista no Pix."
    assert extract_prices_from_snippet(snippet) == [Decimal("3599.00"), Decimal("2899.90")]


def test_extract_from_html_json_ld_product():
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "SSD Kingston NV2 1TB",
        "offers": {
          "@type": "Offer",
          "price": "329.90",
          "availability": "https://schema.org/InStock"
        }
      }
      </script>
    </head><body><h1>SSD Kingston NV2 1TB</h1></body></html>
    """
    offer = extract_from_html(html, "https://www.lojavtex.com.br/ssd-1tb/p")
    assert offer is not None
    assert offer.title == "SSD Kingston NV2 1TB"
    assert offer.price == Decimal("329.90")
    assert offer.in_stock is True
    assert offer.store == "lojavtex.com.br"
    assert offer.provider == "direct_url:jsonld"


def test_extract_from_html_json_ld_out_of_stock_and_graph():
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@graph": [
          {"@type": "WebPage", "name": "Página"},
          {
            "@type": "Product",
            "name": "Placa de Vídeo RTX 4070",
            "offers": [
              {"@type": "Offer", "price": "3999.00", "availability": "https://schema.org/OutOfStock"},
              {"@type": "Offer", "price": "4199.90", "availability": "https://schema.org/InStock"}
            ]
          }
        ]
      }
      </script>
    </head><body></body></html>
    """
    offer = extract_from_html(html, "https://www.loja.com.br/rtx-4070")
    assert offer is not None
    # Deve preferir a oferta em estoque
    assert offer.price == Decimal("4199.90")
    assert offer.in_stock is True


def test_extract_from_html_next_data_pix_priority():
    html = """
    <html><head><title>KaBuM!</title></head><body>
      <script id="__NEXT_DATA__" type="application/json">
      {
        "props": {
          "pageProps": {
            "product": {
              "friendlyName": "Placa de Video RTX 4070 Super 12GB",
              "price": 4399.90,
              "priceWithDiscount": 3799.99,
              "available": true
            }
          }
        }
      }
      </script>
    </body></html>
    """
    offer = extract_from_html(html, "https://www.kabum.com.br/produto/12345")
    assert offer is not None
    assert offer.price == Decimal("3799.99")
    assert offer.title == "Placa de Video RTX 4070 Super 12GB"
    assert offer.provider == "direct_url:next_data"


def test_extract_from_html_css_selector_priority():
    html = """
    <html><head>
      <meta property="og:title" content="Monitor LG UltraGear 27" />
      <meta property="product:price:amount" content="1299.00" />
    </head><body>
      <h4 class="finalPrice">R$ 1.099,90</h4>
    </body></html>
    """
    offer = extract_from_html(
        html,
        "https://www.kabum.com.br/produto/999",
        css_selectors=["h4.finalPrice"],
    )
    assert offer is not None
    assert offer.price == Decimal("1099.90")
    assert offer.provider == "direct_url:css"


def test_extract_from_html_opengraph_fallback():
    html = """
    <html><head>
      <meta property="og:title" content="Mouse Logitech G Pro" />
      <meta property="product:price:amount" content="549,90" />
      <meta property="product:availability" content="out of stock" />
    </head><body></body></html>
    """
    offer = extract_from_html(html, "https://www.minhaloja.com.br/mouse")
    assert offer is not None
    assert offer.price == Decimal("549.90")
    assert offer.in_stock is False
    assert offer.provider == "direct_url:meta"
