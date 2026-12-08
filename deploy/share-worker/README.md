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

Na raiz do repositório:

```bash
python3 -m src.sharing.share preparar      # monta working_data/share/staging
python3 -c "from pathlib import Path; from src.sharing.shell import build_shell; build_shell(Path('web'), Path('working_data/share/shell'))"
node deploy/share-worker/dev/local.mjs [--logado] [--porta 8767] [--shell DIR] [--staging DIR]
```

O segundo comando só remonta o shell (`working_data/share/shell`) e termina. Não use `visualizar`
aqui: ele também remonta o shell, mas fica servindo a prévia em primeiro plano e bloqueia o terminal.

Sem `--logado` o visitante não tem login (`/p/...` responde 403). Com `--logado` o harness assina um
token de teste e o código real de verificação roda contra um certs local. Abre em
`http://127.0.0.1:8767/` (apenas loopback; requisições com outro `Host`, como num ataque de DNS
rebinding, recebem 421).

## Worker x `visualizar`

O Worker e a prévia (`visualizar`) têm as mesmas rotas e os mesmos códigos de status, mas diferem de
propósito em quatro pontos: `Cache-Control` (a prévia usa `no-store` em tudo), `/robots.txt` (só o
Worker), 405 no Worker contra 501 na prévia para métodos não permitidos, e percent-decoding (o Worker
nunca decodifica o caminho). Os padrões `KEY_RE`/`VOLTA_RE` e a lista do shell são fixados como
gêmeos por `tests/test_share_twins.py`. A validade das entradas abertas é outra diferença intencional:
só o Worker aplica o prazo (410); a prévia ignora a expiração.

Objetos abertos (`/a/...`) ficam em cache nos navegadores por até 5 minutos (`public, max-age=300`).
Retirar uma entrada aberta pode levar até 5 minutos para sumir para quem já a abriu.

Expiração: o documento da entrada aberta (`a/<sid>.json`) pode ter o metadado R2 `expires-at`
(`AAAA-MM-DDTHH:MM:SSZ`, UTC). Em toda requisição a `/a/...` (documento ou vídeo, GET ou HEAD) o Worker
consulta esse metadado: sem ele, serve como antes; com data futura, serve com `max-age` limitado ao
tempo restante (no máximo 300 s); com data passada, igual ao instante atual ou malformada, responde
410 `Este link expirou.` com `Cache-Control: no-store`. Respostas de sucesso (200/206) de uma entrada com
prazo válido levam `X-Link-Expires-At: <valor>` (o `share conferir` compara com o manifesto); sem prazo, sem o
cabeçalho. Vídeo sem o documento da entrada: 404. As rotas
`/p/...` não são afetadas.

## Deploy

O deploy é feito por `python3 -m src.sharing.share implantar` (monta o shell, renderiza o
`wrangler.toml` ignorado pelo git a partir de `working_data/share/config.json` e roda
`wrangler deploy`; `--simular` valida com `--dry-run`). O envio dos vídeos e JSON ao R2 é o
`publicar`, e `conferir` testa o site publicado. A configuração única (R2, remote do rclone, aplicativo
Access) e o uso do dia a dia estão em [`docs/SHARING.md`](../../docs/SHARING.md). Nada de hostname,
conta, domínio de equipe, `aud` ou e-mail reais entra neste repositório.
