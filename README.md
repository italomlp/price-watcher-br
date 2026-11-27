# Price Watcher BR (100% Gratuito / CasaOS)

Monitor de preços **100% open-source e R$ 0/mês** para rodar no seu **homelab Linux com CasaOS** (ou qualquer Docker), buscando produtos por **código (EAN/GTIN/modelo)**, **nome** ou **URL direta** e enviando alertas via **Telegram**, **ntfy** ou **Discord**.

## Como funciona sem pagar APIs?

A stack combina 4 camadas gratuitas rodando na rede residencial do seu homelab:

1. **SearXNG local (Docker)** — metabuscador open-source já pré-configurado com API JSON (`pt-BR`) na rede interna, usado para descobrir URLs de produtos em lojas brasileiras (a cada ~3h ou sob demanda).
2. **Catálogos JSON públicos (VTEX, Shopify e WooCommerce)** — consulta direta e gratuita em lojas brasileiras que usam essas plataformas (inclusive busca exata por **EAN** em lojas VTEX).
3. **API Oficial do Mercado Livre (opcional e gratuita)** — usa conta grátis em `developers.mercadolivre.com.br` (OAuth2) para buscar anúncios novos no Brasil sem scraping.
4. **Extrator Direto de URLs a cada 10 minutos** — verifica as URLs descobertas pelo SearXNG e URLs manuais via `JSON-LD` (`schema.org/Product`), `__NEXT_DATA__` (KaBuM!, lojas Next.js), OpenGraph e seletores CSS para preço no **Pix**, com jitter aleatório e backoff automático em `403`/`429` (sem burlar CAPTCHA).

> **Aviso sobre Shopee e contas pessoais:** **não** recomendamos usar cookies ou login da sua conta pessoal da Shopee para automação contínua. A Shopee aplica antifraude rigoroso (fingerprint de dispositivo e sessão), e requisições periódicas autenticadas podem gerar restrição de cupons/moedas ou suspensão da conta. Para Shopee, prefira manter a descoberta passiva sem login ou usar a API oficial do Programa de Afiliados da Shopee Brasil.

---

## Instalação em 1 minuto pela UI do CasaOS (Zero SSH!)

Graças ao workflow em `.github/workflows/docker-publish.yml`, as duas imagens (`price-watcher-br` e `price-watcher-searxng`) são publicadas automaticamente no **GitHub Container Registry (`ghcr.io`)** para `amd64` e `arm64`, e o `config.yaml` padrão é criado automaticamente na primeira execução.

1. Abra o painel do **CasaOS** no navegador;
2. Clique em **App Store** → **Custom Install** → **Import** (no topo);
3. Cole o conteúdo de [`docker-compose.casaos.yml`](docker-compose.casaos.yml) e clique em **Submit**;
4. Preencha nos campos visuais do CasaOS o canal de notificação que preferir:
   - **Telegram**: `TELEGRAM_BOT_TOKEN` (via `@BotFather`) e `TELEGRAM_CHAT_ID` (via `@userinfobot`);
   - **ntfy** (opcional): `NTFY_URL` e `NTFY_TOPIC`;
   - **Discord** (opcional): `DISCORD_WEBHOOK_URL`.
5. Clique em **Install** e aguarde ~30 segundos. O ícone do **Price Watcher BR** aparecerá no dashboard apontando para `http://<IP-DO-SEU-CASAOS>:8095`!

> **Dica:** para personalizar lojas VTEX/Shopify/WooCommerce ou seletores de Pix depois, basta abrir o app **Files** do próprio CasaOS e editar `/DATA/AppData/price-watcher-br/config/config.yaml`.

---

## Instalação Alternativa via SSH (Build local)

```bash
git clone https://github.com/italomlp/price-watcher-br.git /DATA/AppData/price-watcher-br
cd /DATA/AppData/price-watcher-br
cp .env.example .env
cp config.example.yaml config.yaml
nano .env
docker compose up -d --build
```

---

## Comandos do Bot do Telegram

Com `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` e `TELEGRAM_BOT_POLLING=true`, você gerencia tudo direto do celular:

- `/buscar 2999 | PlayStation 5 Slim | ean=0711719577294 | min=2200 | excluir=capa,usado,controle`
- `/url 350 https://www.kabum.com.br/produto/380745/... SSD 1TB`
- `/listar` — lista todos os monitoramentos e últimos preços
- `/checar` ou `/checar 1` — força verificação imediata
- `/pausar 1` / `/retomar 1` / `/remover 1`
- `/status` — saúde dos domínios e provedores

---

## Comandos CLI úteis (testes e diagnóstico)

```bash
# Testar extração de uma URL específica
price-watcher test-url "https://www.kabum.com.br/produto/..."

# Testar busca gratuita (SearXNG + Catálogos JSON + ML API)
price-watcher test-search "PlayStation 5 Slim" --ean 0711719577294

# Rodar uma rodada única de checagem (útil para cron ou debug)
price-watcher check --once --discover
```

---

## Testes Automatizados

```bash
pip install -e ".[dev]"
pytest -v
```
