# Pendências de Deploy e Entrega — AV3

A parte de código da AV3 está concluída na branch `main` (integração entre Wishlist API e Serviço de Preços, cliente CheapShark, HMAC-SHA256, Outbox/Webhook, login com GitHub (OAuth 2.0), Frontend Streamlit, 23 testes automatizados em `tests/` e relatório técnico em `docs/relatorio_arquitetura.md` / `.tex`).

Restam as etapas de infraestrutura, configuração na nuvem e conferência final abaixo.

---

## 1. Banco de Dados (Aiven)

> O host `mysql-22174392-gabrieldsn2006-06ac.g.aivencloud.com` não está resolvendo DNS no momento (provavelmente pausado por inatividade no plano gratuito).

- [ ] Entrar no painel da Aiven e ligar o serviço MySQL (**Power on**).
- [ ] Executar [`price_service/migrations.sql`](../price_service/migrations.sql) para criar o banco separado do Serviço de Preços (`CREATE DATABASE IF NOT EXISTS prices;`).
- [ ] Executar [`migrations/004_github_oauth.sql`](../migrations/004_github_oauth.sql) no banco `wishlist` (cria a coluna `github_id`, usada no login com GitHub).
- [ ] *(Opcional)* Executar [`migrations/003_remove_otp.sql`](../migrations/003_remove_otp.sql) no banco `wishlist` para remover as colunas antigas de SMS (`otp_hash`, `otp_expires_at`, `otp_attempts`).

---

## 2. Gerar a Chave Compartilhada (`INTERNAL_SECRET`)

- [ ] Gerar uma chave segura rodando uma vez no terminal:
  ```bash
  python -c "import secrets; print(secrets.token_hex(32))"
  ```
- [ ] Guardar essa chave para usar **exatamente o mesmo valor** na **Wishlist API**, no **Serviço de Preços** (Render) e nos **Secrets do GitHub Actions**.

---

## 3. Render (Configurar os 3 Web Services)

### Wishlist API (serviço já existente)
- [ ] Remover as variáveis antigas de SMS/Twilio (`SMS_*`, `TWILIO_*`).
- [ ] Adicionar `INTERNAL_SECRET` (chave gerada acima).
- [ ] Adicionar `PRICE_SERVICE_URL` com a URL do Serviço de Preços criado abaixo.
- [ ] Adicionar as variáveis do login com GitHub (ver seção 4): `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_REDIRECT_URI=https://sistema-de-wishlist.onrender.com/auth/github/callback` e `FRONTEND_URL` (URL do frontend criado abaixo).
- [ ] Confirmar que `https://sistema-de-wishlist.onrender.com/` responde `200 OK` após religar a Aiven.

### Serviço de Preços (criar novo Web Service)
- [ ] Criar Web Service apontando para este repositório com:
  - **Root Directory:** `price_service`
  - **Build Command:** `pip install -r requirements.txt`
  - **Start Command:** `uvicorn main:app --host 0.0.0.0 --port $PORT`
- [ ] Configurar as variáveis de ambiente:
  - `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD` (mesmos dados da Aiven)
  - `DB_NAME=prices`
  - `DB_SSL_CA=ca.pem`
  - `INTERNAL_SECRET` (mesma chave)
  - `WISHLIST_API_URL=https://sistema-de-wishlist.onrender.com`
  - `CHEAPSHARK_USER_AGENT=WishlistAV3/1.0`

### Frontend Streamlit (criar novo Web Service)
- [ ] Criar Web Service apontando para este repositório com:
  - **Root Directory:** `frontend`
  - **Build Command:** `pip install -r requirements.txt`
  - **Start Command:** `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`
- [ ] Configurar a variável de ambiente:
  - `API_URL=https://sistema-de-wishlist.onrender.com`

---

## 4. Login com GitHub (OAuth App)

- [ ] Em **github.com → Settings → Developer settings → OAuth Apps → New OAuth App**, criar o app com:
  - **Homepage URL:** URL do frontend no Render
  - **Authorization callback URL:** `https://sistema-de-wishlist.onrender.com/auth/github/callback`
- [ ] Copiar o **Client ID**, gerar um **Client secret** e colocar os dois na Wishlist API no Render (`GITHUB_CLIENT_ID` e `GITHUB_CLIENT_SECRET`).
- [ ] Testar pelo frontend: **Entrar com GitHub** → autorizar → voltar logado.

---

## 5. GitHub Actions (`Verificar preços`)

> As últimas execuções automáticas do workflow falharam porque os Secrets e o Serviço de Preços ainda não foram configurados.

- [ ] Acessar **Settings → Secrets and variables → Actions** e cadastrar os 3 secrets:
  - `INTERNAL_SECRET`
  - `PRICE_SERVICE_URL`
  - `WISHLIST_API_URL`
- [ ] Ir em **Actions → Verificar preços → Run workflow** e confirmar execução com sucesso (verde).

---

## 6. Finalização e Entrega da AV3

- [ ] Atualizar no [`README.md`](../README.md) as URLs reais do Serviço de Preços e do Frontend no Render (substituindo os placeholders `https://<nome-do-servico>.onrender.com` e `https://<nome-do-frontend>.onrender.com`).
- [ ] Testar o fluxo completo em produção pelo Frontend: criar/logar usuário (com senha e com GitHub) → adicionar jogo à wishlist → visualizar preço da CheapShark → disparar workflow `Verificar preços`.
- [ ] Gerar o PDF final do relatório a partir de [`docs/relatorio_arquitetura.tex`](relatorio_arquitetura.tex) (4 páginas).
- [ ] Alinhar um commit individual do **Lorenzo** na fase AV3 (ex.: atualização das URLs finais no `README.md` ou ajuste pós-deploy), já que o critério da disciplina considera commits individuais.
