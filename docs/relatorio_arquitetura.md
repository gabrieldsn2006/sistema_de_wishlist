# Relatório Técnico de Arquitetura e Decisões de Integração — AV3

**Instituição:** Universidade de Fortaleza (UNIFOR) — Projeto Final AV3  
**Disciplina:** Técnicas de Integração de Sistemas  
**Equipe:** Victor Lins Gurgel do Amaral · Lorenzo Barros Calheiros Pinheiro · Gabriel De Sousa Nobre  
**Repositório:** `https://github.com/gabrieldsn2006/sistema_de_wishlist`

---

## 1. Visão Geral da Arquitetura e Funcionalidades

O **Sistema de Wishlist de Jogos** é uma aplicação distribuída voltada ao acompanhamento de preços de jogos digitais para PC. O sistema permite que usuários criem contas ou entrem com sua conta do GitHub, montem suas listas de desejos a partir de um catálogo gerenciado por administradores, consultem em tempo real o menor preço atual, loja, desconto, link da oferta e menor preço histórico (em dólar, USD), e recebam alertas automáticos sempre que um jogo da lista entra em promoção.

Para atender aos requisitos de integração, segurança e implantação em nuvem, a solução combina **dois sistemas de API próprios** — a **Wishlist API** (`src/`) e o **Serviço de Preços** (`price_service/`) — integrados a **dois sistemas externos** (**CheapShark API** e **GitHub OAuth 2.0**), além do agendador **GitHub Actions** e da interface web em **Streamlit** (`frontend/`).

| Sistema / Componente | Pasta / Origem | Papel e Funcionalidades |
|---|---|---|
| **Wishlist API** | [`src/`](../src/) | Cadastro/login (senha e GitHub OAuth 2.0), sessão em cookie assinado, controle de acesso (`admin`/`user`), catálogo de jogos, wishlists e alertas |
| **Serviço de Preços** | [`price_service/`](../price_service/) | Rastreamento na CheapShark, histórico temporal de preços, verificação em lote (`POST /check`) e entrega via *outbox*/webhook |
| **Frontend Web** | [`frontend/`](../frontend/) | Interface em Streamlit por papel (`user`: catálogo, wishlist com preços e alertas; `admin`: gestão de catálogo e usuários) |
| **CheapShark API** | Externa (REST pública) | Consulta de jogos, ofertas em múltiplas lojas de PC e menor preço histórico (USD) |
| **GitHub OAuth 2.0** | Externa (OAuth 2.0) | Autenticação social via fluxo *Authorization Code*, fornecendo perfil e e-mail verificado do usuário |
| **GitHub Actions** | [`.github/workflows/check-prices.yml`](../.github/workflows/check-prices.yml) | Agendador externo que desperta os serviços e dispara `POST /check` a cada 6 horas |

```mermaid
flowchart TB
    GHO["GitHub OAuth 2.0<br/>(Externa)"]
    FE["Frontend (Streamlit)<br/>frontend/app.py"]
    WA["Wishlist API (FastAPI)<br/>src/main.py"]
    PS["Serviço de Preços (FastAPI)<br/>price_service/main.py"]
    DBW[("MySQL Aiven<br/>Banco: wishlist")]
    DBP[("MySQL Aiven<br/>Banco: prices")]
    CS["CheapShark API v1.0<br/>(Externa)"]
    GHA["GitHub Actions<br/>Cron 6h"]

    GHO <-->|"OAuth 2.0 (Auth Code)"| WA
    FE -->|"REST/JSON + Cookie assinado"| WA
    WA -->|"REST/JSON + HMAC (/tracked, /prices)"| PS
    PS -->|"Webhook + HMAC (/webhooks/price-drop)"| WA
    WA -->|"MySQL TLS (ca.pem)"| DBW
    PS -->|"MySQL TLS (ca.pem)"| DBP
    PS -->|"REST GET (lotes de 25)"| CS
    GHA -->|"GET / e POST /check (HMAC)"| PS
```

---

## 2. Por que Dois Serviços (`Wishlist API` e `Serviço de Preços`)?

Em vez de embutir coleta externa, histórico de preços e agendamento dentro de uma única API monolítica, a equipe separou a arquitetura em dois serviços independentes por quatro razões técnicas:

- **Separação de domínios e coesão:** a **Wishlist API** (`src/`) concentra o domínio centrado no usuário (identidade, autenticação, papéis `admin`/`user`, catálogo e wishlists). O **Serviço de Preços** (`price_service/`) cuida exclusivamente de coleta externa, séries temporais (`price_history`), varreduras em lote e entrega confiável de eventos (`webhook_outbox`), sem conhecer usuários ou sessões.
- **Reaproveitamento da base anterior sem reescrita:** a estrutura central da Wishlist API foi preservada, recebendo apenas o cliente HTTP [`src/price_client.py`](../src/price_client.py), o módulo de login social [`src/github_oauth.py`](../src/github_oauth.py) e o receptor de alertas [`src/routers/alerts.py`](../src/routers/alerts.py).
- **Isolamento de falhas e degradação controlada:** instabilidades na CheapShark ou a hibernação do Serviço de Preços no Render gratuito **não derrubam o login nem a wishlist**. Em `src/price_client.py`, falhas de comunicação retornam `None` (`PriceServiceUnavailable`) e o endpoint `GET /wishlist` ([`src/routers/wishlist.py`](../src/routers/wishlist.py)) informa `price_status` (`"ok"`, `"not_tracked"` ou `"unavailable"`), reagendando automaticamente via `BackgroundTasks` jogos ainda não monitorados (*self-healing*).
- **Bancos separados (*Database per Service*):** embora compartilhem a instância MySQL da Aiven por restrição de custo, cada serviço utiliza seu próprio banco lógico (`DB_NAME=wishlist` e `DB_NAME=prices`) e migrações independentes, sem `JOIN` entre domínios. No Render, sobem em Web Services isolados com `requirements.txt` enxutos.

| Critério | Monólito (Tudo em `src/`) | Dois Serviços (Arquitetura Adotada) |
|---|---|---|
| **Impacto de falha externa** | Erro ou lentidão na CheapShark pode travar rotas do usuário | Falha isolada; wishlist segue operando (`price_status: "unavailable"`) |
| **Persistência** | Tabelas acopladas no mesmo banco | Bancos separados (`wishlist` e `prices`); comunicação via HTTP |
| **Deploy e reuso** | Dependências misturadas; difícil reutilizar o monitor | Deploys independentes no Render; Serviço de Preços reutilizável |

---

## 3. Uso Independente e Comercialização do Serviço de Preços

Por ter sido modelado em [`price_service/models.py`](../price_service/models.py) e [`price_service/main.py`](../price_service/main.py) sem nenhuma dependência de `users`, `wishlist` ou sessão de login, o Serviço de Preços funciona como um **componente autônomo** (*standalone*). Seu contrato genérico recebe apenas pares `{game_id, title}` em `POST /tracked`, expõe preços e histórico em `GET /prices` e `GET /prices/{game_id}/history`, e notifica quedas de preço via webhook para a URL configurada em `WISHLIST_API_URL` assinada com `INTERNAL_SECRET`.

### Exemplos de Uso Independente (Sem a Wishlist API)

1. **Bot de Promoções (Discord / Telegram / WhatsApp):** um servidor de bot cadastra os jogos mais populares via `POST /tracked` e configura sua própria rota como destino do webhook. A cada `POST /check`, sempre que um jogo cair de preço, o bot publica automaticamente no canal o preço antigo, o preço novo, a loja e o link `deal_url`.
2. **Portal Editorial / Blog Gamer ou Extensão de Navegador:** um site de análises consome `GET /prices?game_ids=...` e `GET /prices/{game_id}/history` para exibir o menor preço histórico (`cheapest_ever`), a loja mais barata atual e o gráfico de variação de preços diretamente na página de cada jogo.
3. **Monitoramento Competitivo para Lojistas:** uma loja digital acompanha o histórico de preços de títulos concorrentes para ajustar campanhas promocionais automaticamente.

### Como Vender como Serviço Separado (API-as-a-Service / SaaS B2D)

Para comercializar o `price_service/` como um produto independente voltado a desenvolvedores e empresas:

- **Adaptação arquitetural mínima:** introduzir suporte *multi-tenant* com uma tabela de clientes assinantes (`api_key` / `client_id`, `webhook_url` própria, `signing_secret` HMAC por cliente e cota máxima de jogos monitorados).
- **Proposta de valor:** quem contrata evita implementar limites de lote da CheapShark (25 IDs), tratamento de `HTTP 429`, cache de lojas, armazenamento de histórico temporal e entrega confiável de webhooks com *Outbox* e idempotência.
- **Modelo de monetização em camadas:**

| Plano | Limite de Jogos | Frequência de Checagem | Histórico e Recursos |
|---|---|---|---|
| **Free** | Até 25 jogos | A cada 12 horas | Histórico de 30 dias e webhook padrão |
| **Pro** | Até 500 jogos | A cada 1 hora | Histórico completo, webhooks prioritários e retry estendido |
| **Enterprise** | Ilimitado | Sob demanda / SLA | Múltiplas fontes de preço e conversão USD → BRL |

---

## 4. REST/JSON da Wishlist API para o Serviço de Preços

A comunicação de saída da Wishlist API (`src/price_client.py`) utiliza **REST/JSON síncrono** porque responde a demandas imediatas da interface:

- **Consulta em lote sob demanda (`GET /prices?game_ids=1,2,3`):** quando o usuário abre `GET /wishlist`, o preço precisa ser exibido na hora. Buscar todos os IDs em uma única requisição evita o antipadrão **$N+1$ chamadas HTTP** (com `TIMEOUT = 10s`).
- **Sincronização assíncrona via `BackgroundTasks`:** em `POST /wishlist`, `DELETE /wishlist/{id}`, `PUT /games/{id}` e `DELETE /games/{id}`, a Wishlist API responde imediatamente ao usuário e dispara `POST /tracked` ou `DELETE /tracked/{game_id}` em segundo plano. A API só remove um jogo do monitoramento se `controllers.game_is_wished` confirmar que nenhum outro usuário o deseja, e re-rastreia automaticamente se o administrador alterar o título do jogo.
- **Simplicidade e testabilidade:** ambos os serviços usam FastAPI + Pydantic (validação estrita devolvendo `HTTP 422`), facilitando testes no Swagger (`/docs`) e no Postman.

---

## 5. Webhook do Serviço de Preços para a Wishlist API (e Por que não Mensageria)

No sentido inverso (`Serviço de Preços → Wishlist API`), a escolha foi um **Webhook orientado a eventos** (`POST /webhooks/price-drop`):

- **Adequação ao evento:** a queda de preço nasce no Serviço de Preços durante o `/check` e ocorre poucas vezes. A alternativa seria a Wishlist API fazer *polling* frequente perguntando *"baixou?"*, desperdiçando requisições. Com o webhook, a notificação só é emitida quando `new_price <= old_price - 0.01`, demonstrando dois padrões complementares no projeto (requisição-resposta em um sentido e orientado a eventos no outro).
- **Por que não mensageria (RabbitMQ / Kafka):** um *broker* adicionaria um terceiro serviço para hospedar e manter; além disso, o Render gratuito coloca serviços para dormir e não executa processos consumidores contínuos em segundo plano. Para o baixo volume de checagens diárias, **Webhook + Outbox + Idempotência** garante confiabilidade equivalente sem infraestrutura extra (caso um *broker* fosse exigido futuramente, o CloudAMQP possui plano gratuito).
- **Entrega confiável e idempotente ([`price_service/notifier.py`](../price_service/notifier.py) e [`src/models.py`](../src/models.py)):** todo evento é persistido antes na tabela `webhook_outbox`; no `flush`, o serviço desperta a Wishlist API (`GET /`, timeout de 90 s) e envia com até 10 tentativas. O `event_id` determinístico (`{game_id}-{storeID}-{new_price:.2f}-{YYYYMMDD}`) somado à `UniqueConstraint("user_id", "event_id", name="uq_alert_user_event")` em `alerts` garante que reenvios nunca gerem alertas duplicados.

---

## 6. CheapShark como Sistema Externo

A **CheapShark API v1.0** foi escolhida por ser **gratuita, dispensar cadastro ou chave de API** e consolidar ofertas de várias lojas de PC (Steam, GOG, Green Man Gaming, GameBillet, etc.), retornando já prontos o preço atual, o preço normal, o percentual de desconto e o menor preço histórico (`cheapestPriceEver`).

| Critério | CheapShark (Escolhida) | Steam Store API | IsThereAnyDeal | RAWG API |
|---|---|---|---|---|
| **Chave / Cadastro** | Não exige | Sem endpoint oficial de preços | Exige aprovação/API key | Exige API key |
| **Cobertura** | Múltiplas lojas PC | Apenas Steam | Múltiplas lojas PC | Metadados (sem preços) |
| **Menor Histórico** | Nativo (`cheapestPriceEver`) | Não fornece | Fornece | Não fornece |
| **Consultas em Lote** | Até 25 `gameID`s (`?ids=`) | Não otimizado | Sim | Não aplicável |

- **Limitações aceitas e mitigadas em [`price_service/cheapshark.py`](../price_service/cheapshark.py):** preços exclusivamente em dólar (`currency = "USD"`), obrigatoriedade de `User-Agent` descritivo (`WishlistAV3/1.0`), *rate limit* (`HTTP 429` tratado pela exceção `RateLimited`), máximo de 25 IDs por consulta (`BATCH_SIZE = 25`), limite de `RESOLVE_PER_CHECK = 10` buscas novas por rodada, cache em memória de 24h para `/stores` e uso do link oficial `https://www.cheapshark.com/redirect?dealID=...`. Como só o Serviço de Preços fala com ela via padrão *Adapter*, trocar de fornecedor no futuro não afeta a Wishlist API.

---

## 7. GitHub Actions como Agendador — Justificativa, Custo e Escala

O workflow [`.github/workflows/check-prices.yml`](../.github/workflows/check-prices.yml) atua apenas como um disparador externo agendado (`cron: "0 */6 * * *"` e `workflow_dispatch`), acordando ambos os serviços no Render (`GET /`) e chamando `POST /check` com assinatura HMAC. Foi escolhido porque o plano gratuito do Render hiberna serviços após 15 minutos (matando agendadores em memória) e o Cron Job nativo do Render é pago.

Sobre **custo e escalabilidade com o aumento de jobs**:

1. **Custo em repositórios públicos e privados:** em **repositórios públicos** (como este projeto), os runners padrão do GitHub Actions (`ubuntu-latest`) são **totalmente gratuitos e possuem minutos ilimitados** (*unmetered*), não havendo cobrança por quantidade de execuções. Mesmo em repositórios privados, o plano gratuito inclui **2.000 minutos/mês**; 4 execuções diárias de ~1–2 min consomem cerca de 120–240 min/mês (~10% da cota).
2. **O número de jobs não cresce com o número de usuários ou jogos:** aumentar a base de usuários ou o catálogo monitorado **não cria novos jobs no GitHub Actions**. Continua existindo **apenas 1 único job agendado** chamando `POST /check`, enquanto o crescimento de jogos é absorvido internamente em lotes de 25 IDs na CheapShark.
3. **Limitações reais de escala (análise crítica):** em um cenário comercial privado de alta frequência ou SLA rígido, o GitHub Actions limita a **concorrência simultânea** (20 jobs no plano Free, 40 no Pro, 60 no Team), o `cron` pode sofrer atrasos de alguns minutos sob carga da plataforma, workflows agendados são desativados após 60 dias sem atividade no repositório e repositórios privados pagam por minuto excedente. Como o acoplamento é mínimo (apenas uma chamada HTTP assinada a `POST /check`), migrar o gatilho para **AWS EventBridge**, **Cloud Scheduler** ou **Render Cron Job** exige **zero alteração no código** dos dois serviços.

---

## 8. Segurança, Autenticação (OAuth 2.0 e HMAC) e Implantação

- **Autenticação de usuários (e-mail/senha e GitHub OAuth 2.0):**
  - *Login tradicional e sessão:* senhas protegidas com hash **Argon2** (`pwdlib`) e sessão *stateless* em cookie assinado (`itsdangerous`, `HttpOnly`, `SameSite=Lax`, `Secure` em produção, validade de 8h), sem uso de Bearer Token na API. O campo `session_version` permite revogar sessões em todos os dispositivos (`POST /auth/logout-all`) e o controle de acesso RBAC (`require_admin`, `require_user`) separa gestão do catálogo (`admin`) de listas e alertas pessoais (`user`). A verificação em duas etapas por SMS da versão anterior foi descontinuada ([`migrations/003_remove_otp.sql`](../migrations/003_remove_otp.sql)) pelas limitações do modo *trial* do Twilio, preservando `stage: "active"` em [`src/security.py`](../src/security.py) para invalidar cookies pendentes legados.
  - *Login com GitHub (OAuth 2.0 — Authorization Code):* implementado em [`src/github_oauth.py`](../src/github_oauth.py), [`src/routers/auth.py`](../src/routers/auth.py), [`migrations/004_github_oauth.sql`](../migrations/004_github_oauth.sql) e [`frontend/app.py`](../frontend/app.py). As rotas `/auth/github/login` (`?to=api` ou `?to=frontend`), `/auth/github/callback` e `/auth/github/ticket` protegem o fluxo contra CSRF com `state` aleatório em cookie assinado (`github_oauth`, 10 min), trocam o `code` pelo *access token* apenas no servidor para ler `/user` e `/user/emails` (exigindo e-mail verificado), vinculam a conta por `github_id` ou e-mail existente e descartam imediatamente o token do GitHub, emitindo o mesmo cookie de sessão da API. Pelo Streamlit (`?to=frontend`), um *ticket* assinado válido por 60 s transfere a autenticação para a sessão HTTP do servidor frontend.
- **Autenticação entre serviços (HMAC-SHA256) e transporte:** [`src/signing.py`](../src/signing.py) e [`price_service/signing.py`](../price_service/signing.py) assinam `timestamp\nMÉTODO\ncaminho?query\ncorpo` com `INTERNAL_SECRET` nos headers `X-Timestamp` (janela anti-*replay* de 300 s) e `X-Signature: sha256=<hex>`, comparados via `hmac.compare_digest`. Todo tráfego externo usa HTTPS no Render e TLS com `ca.pem` no MySQL da Aiven.
- **Implantação e validação:** a solução opera em três Web Services publicados no Render — Wishlist API (`https://sistema-de-wishlist.onrender.com`), Serviço de Preços (`https://wishlist-precos.onrender.com`) e Frontend Streamlit (`https://sistema-de-wishlist-front.onrender.com`) — conectados aos dois bancos isolados na Aiven e ao agendamento periódico no GitHub Actions. Todo o ecossistema — incluindo busca/lotes da CheapShark, fluxo GitHub OAuth 2.0, assinatura HMAC, *outbox*, webhook idempotente e fluxo integrado ponta a ponta — é coberto por uma suíte de **23 testes automatizados** (`tests/`).

**Conclusão:** A separação entre `Wishlist API` e `Serviço de Preços` atende integralmente aos requisitos da disciplina com fronteiras arquiteturais reais, garantindo isolamento de falhas externas, independência de dados e viabilidade comercial do monitor de preços, combinando comunicação síncrona (REST) e orientada a eventos (Webhook + Outbox) com autenticação híbrida (cookie assinado, GitHub OAuth 2.0 e HMAC-SHA256) e implantação em nuvem.
