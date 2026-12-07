# Worker de compartilhamento (fase 3)

Cloudflare Worker que serve o app (shell) e as viagens compartilhadas. É o "gêmeo de produção" de
`src/sharing/preview.py`: mesmas rotas, mais verificação do token do Cloudflare Access, Range,
cabeçalhos de segurança e CSP. Módulos ES simples, sem dependências npm e sem build.

## Arquivos

- `src/worker.js`: roteamento. `/a/...` (abertas, sem login), `/p/...` (privadas, só com token Access
  válido; sem configuração Access válida responde 403), `/p/entrar` (volta ao app), `robots.txt` e o shell.
- `src/ranges.js`: respostas de objetos do R2 com `Range`/`206`/`416`.
- `src/access.js`: verificação do JWT do Access (`Cf-Access-Jwt-Assertion`), cache das chaves (JWKS).
- `src/headers.js`: cabeçalhos de segurança e CSP (hashes dos scripts inline do `index.html`).
- `test/`: testes (`node:test`) com dados sintéticos.
- `wrangler.template.toml`: modelo com placeholders. O `wrangler.toml` real não é versionado.
- `dev/local.mjs`: roda o Worker de verdade localmente (só Node, nunca vai para o deploy).

## Testes

```bash
node --test deploy/share-worker/test/*.test.js
python3 -m unittest discover -s tests      # inclui esta suíte (tests/test_share_worker.py)
```

## Rodar localmente

```bash
python3 -m src.sharing.share preparar      # monta working_data/share/staging
python3 -m src.sharing.share visualizar    # remonta working_data/share/shell e abre a prévia (Ctrl+C para parar)
node deploy/share-worker/dev/local.mjs [--logado] [--porta 8767] [--shell DIR] [--staging DIR]
```

Sem `--logado` o visitante não tem login (`/p/...` responde 403). Com `--logado` o harness assina um
token de teste e o código real de verificação roda contra um certs local. Abre em
`http://127.0.0.1:8767/` (apenas loopback).

## Deploy

Fica para a fase 4 (renderizar o `wrangler.toml` a partir da configuração local, bucket R2, domínio,
aplicativo Access e sincronização dos objetos). Nada de hostname, conta, domínio de equipe, `aud` ou
e-mail reais entra neste repositório.
