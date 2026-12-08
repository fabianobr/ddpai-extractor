# Compartilhar viagens com amigos: publicação

Este guia leva do zero (conta Cloudflare vazia) até viagens publicadas e conferidas. Tudo o que é
pessoal (domínio, conta, bucket, e-mails, chaves) fica fora do repositório, em `working_data/` e em
`~/.config/rclone/rclone.conf`. Os nomes abaixo (`viagens.example.com`, `viagens-share`,
`<ACCOUNT_ID>`, `amigo@example.com`) são exemplos: substitua pelos seus.

## 1. Visão geral

```mermaid
flowchart LR
    subgraph Local["Seu computador"]
        A["adicionar / alterar / remover"] --> P["preparar<br/>(transcodifica, monta staging/)"]
        P --> I["implantar<br/>(wrangler deploy)"]
        P --> U["publicar<br/>(rclone para o R2)"]
        U --> C["conferir<br/>(testa o site publicado)"]
        I --> C
    end
    I -->|"Worker + app"| W
    U -->|"vídeos e JSON"| R2[("R2<br/>bucket privado")]
    subgraph Nuvem["Cloudflare"]
        V["Visitante"] --> W["Worker<br/>viagens.example.com"]
        W -->|"/p/... exige login"| AC["Access<br/>(PIN por e-mail ou Google)"]
        W -->|"único acesso"| R2
    end
```

- Entradas **abertas** (`/a/...`): qualquer pessoa com o link, sem login, nunca listadas.
- Entradas **privadas** (`/p/...`): só amigos convidados, depois do login no Access.
- O bucket nunca é público: o Worker é o único caminho até os objetos.
- `implantar` publica o **código** (app e Worker); `publicar` envia o **conteúdo** (vídeos e JSON).
  `preparar` e `visualizar` (fases anteriores) não enviam nada.

## 2. Pré-requisitos

- `ffmpeg` e `ffprobe` (transcodificação para H.264 720p, sem áudio).
- `rclone` (envio ao R2). Se não estiver no `PATH`, aponte a variável `RCLONE`.
- Node 22 e o `wrangler` 4: no `PATH`, ou na variável `WRANGLER` (por exemplo
  `WRANGLER="npx wrangler@4"`), ou nada: sem ambos o CLI usa `npx --yes wrangler@4` sozinho.
- Uma vez, `wrangler login` (abre o navegador, OAuth). Funciona também via `npx --yes wrangler@4 login`.
- Um domínio ou subdomínio cuja zona esteja na sua conta Cloudflare (ex.: `viagens.example.com`).

## 3. Configuração única na Cloudflare

### 3.1 R2 e bucket

1. No painel: **R2 Object Storage** → ativar o R2 (exige forma de pagamento; 10 GB grátis).
2. Criar o bucket (ex.: `viagens-share`). Deixe-o **privado**: não ative a URL pública `r2.dev` nem
   associe um domínio personalizado ao bucket.
3. Anotar o **Account ID** (barra lateral direita da página do R2; 32 caracteres hexadecimais).

### 3.2 Token do R2 e remote do rclone

1. **R2 → Manage API tokens → Create API token**, permissão **Object Read & Write**, limitado ao
   bucket criado. Anote o **Access Key ID** e o **Secret Access Key** (aparecem só uma vez).
2. Criar o remote (o nome é livre; aqui `r2viagens`):

   ```bash
   rclone config create r2viagens s3 \
     provider=Cloudflare \
     access_key_id=<ACCESS_KEY_ID> \
     secret_access_key=<SECRET_ACCESS_KEY> \
     endpoint=https://<ACCOUNT_ID>.r2.cloudflarestorage.com \
     acl=private no_check_bucket=true
   ```

   As chaves ficam em `~/.config/rclone/rclone.conf`, nunca no repositório.

### 3.3 Cloudflare Access (Zero Trust)

1. **Zero Trust → Settings → Authentication → Login methods**: habilite **One-time PIN** e **Google**.
2. Anote o domínio da equipe (**Zero Trust → Settings → Custom Pages**, campo "Team domain"):
   `<equipe>.cloudflareaccess.com`.
3. **Access → Applications → Add an application → Self-hosted**:
   - domínio: `viagens.example.com`, caminho `/p`. O Access protege `/p` e tudo abaixo dele
     (herança de caminho), inclusive `/p/entrar`, o índice privado e os vídeos privados;
   - **Session duration**: `168h` (7 dias);
   - métodos de login: One-time PIN e Google;
   - política **Allow** com a regra "Emails" listando os amigos (`amigo@example.com`).
4. Abrir o aplicativo → **Overview** e copiar o **Application Audience (AUD) Tag** (64 caracteres
   hexadecimais). É o `access_aud` abaixo.

### 3.4 Arquivo de configuração local

Crie `working_data/share/config.json` (a pasta é ignorada pelo git). Todos os valores abaixo são
exemplos: **substitua** cada um. O CLI recusa os valores de exemplo do modelo (`viagens.example.com`,
`example.cloudflareaccess.com`, `AUD_PLACEHOLDER`) e qualquer valor fora do formato.

```json
{
  "hostname": "substitua: o domínio do Access, sem /p (ex.: viagens.suazona.com.br)",
  "account_id": "substitua: Account ID do R2, 32 caracteres hexadecimais",
  "bucket": "substitua: nome do bucket (ex.: viagens-share)",
  "rclone_remote": "substitua: nome do remote do rclone (ex.: r2viagens)",
  "access_team_domain": "substitua: <equipe>.cloudflareaccess.com",
  "access_aud": "substitua: AUD Tag, 64 caracteres hexadecimais"
}
```

| Chave | O que é | Onde achar |
| --- | --- | --- |
| `hostname` | Domínio público do site (Custom Domain do Worker, criado pelo `implantar`) | O mesmo do aplicativo Access, sem o `/p` |
| `account_id` | Conta Cloudflare dona do R2 | R2 → Overview |
| `bucket` | Bucket privado do R2 | R2 → Buckets |
| `rclone_remote` | Nome do remote criado no passo 3.2 | `rclone listremotes` |
| `access_team_domain` | Domínio da equipe Zero Trust | Zero Trust → Settings → Custom Pages |
| `access_aud` | Audience tag do aplicativo Access | Access → Applications → o app → Overview |
| `worker_name` | Nome do Worker (opcional; sem a chave, usa `viagens-share`) | Livre (letras minúsculas, números e hífen) |

O `implantar` renderiza o `deploy/share-worker/wrangler.toml` (ignorado pelo git) a partir desse
arquivo: domínio personalizado (`custom_domain = true`, criado no deploy), `workers_dev = false` e
`preview_urls = false` (nenhum endereço `*.workers.dev`).

## 4. Uso

### 4.1 Primeira vez

```bash
python3 -m src.sharing.share adicionar ID --aberta     # ou --privada; veja os IDs com listar
                                                       # aberta: vale 1 dia (use --valido 12h|3d|sempre para outro prazo)
python3 -m src.sharing.share implantar --simular       # valida com wrangler deploy --dry-run
python3 -m src.sharing.share implantar                 # monta o app e implanta o Worker
python3 -m src.sharing.share publicar --simular        # mostra o plano, não envia
python3 -m src.sharing.share publicar                  # transcodifica, envia ao R2 (pergunta antes; --sim não pergunta)
python3 -m src.sharing.share conferir                  # testa o site publicado
```

`publicar` faz tudo em ordem segura: remoções primeiro, depois vídeos, depois os JSON das entradas e,
por último, `p/index.json`. Cada objeto enviado é registrado no manifesto (`published`): antes de enviar um
objeto novo, o manifesto anota que o envio começou (digest vazio) e, quando o rclone confirma, guarda
o digest. Se a conexão cair ou o processo morrer no meio, basta rodar `publicar` de novo e ele
continua do que falta; um objeto que chegou ao bucket sem confirmação continua conhecido e será
reenviado ou, se a entrada tiver sido removida, apagado. Só chaves da lista permitida chegam
ao rclone.

### 4.2 Dia a dia

1. `adicionar`, `alterar` ou `remover` (veja `listar`).
2. `publicar` (rode antes `publicar --simular` se quiser ver o plano).
3. `conferir`.

### 4.3 Quando o código do site ou do Worker muda

Depois de atualizar o repositório (alterações em `web/` ou em `deploy/share-worker/src/`), rode
`implantar` de novo. Não é preciso `publicar`, a não ser que o conteúdo também tenha mudado.

## 5. Amigos

- **Convidar:** adicione o e-mail na política Allow do aplicativo Access (Zero Trust → Access →
  Applications → o app → Policies). O amigo entra com PIN por e-mail ou com a conta Google.
- **Remover:** tire o e-mail da política **e** revogue as sessões dele (Zero Trust → Access →
  Applications → o app, ou **My Team → Users** → Revoke session). Só tirar da política não derruba
  quem já está logado: a sessão vale até expirar (7 dias).
- **Sessão:** 7 dias (`168h`); depois o amigo faz login de novo.

## 6. Validade e retirada de entradas

### 6.1 Validade do link aberto

Um link **aberto** vence sozinho. Por padrão ele vale **1 dia** (`1d`); escolha outro prazo com `--valido`:

```bash
python3 -m src.sharing.share adicionar ID --aberta --valido 12h   # 12h, 1d, 3d... ou sempre
python3 -m src.sharing.share alterar ID --valido 3d               # estende (ou encurta) sem trocar o link
python3 -m src.sharing.share alterar ID --aberta                  # já aberta: mantém o prazo; vinda de privada: 1d
python3 -m src.sharing.share alterar ID --privada                 # tira o prazo (privada não tem validade)
python3 -m src.sharing.share alterar ID --novo-link               # novo link, mesma visibilidade, câmeras, título e prazo
```

- `--valido` vale só para entradas abertas: com `--privada` é erro.
- `alterar ID --valido X` mantém o mesmo link (o `share_id` não muda). Se o prazo já passou, ele é
  renovado a partir de agora.
- Quando há `config.json` válido, `adicionar` e `alterar` mostram `Válido até …` e o link completo
  (`Link: https://<hostname>/#a-<sid>`). `listar` mostra `aberta até …` ou `aberta (expirada)`.
- `publicar` apaga do bucket os objetos das entradas expiradas (a linha `Expirada(s), tirada(s) do site: …`
  avisa quais foram), mas **mantém a entrada no manifesto**. Para reativar, use `alterar ID --valido X`
  e `publicar` de novo.
- O prazo conta a partir do `adicionar`/`alterar`, **não** do `publicar`: uma transcodificação longa
  consome parte de uma validade curta (com `12h`, por exemplo, o que demorar para publicar já foi descontado).
- Reativar uma entrada expirada (`alterar ID --valido X` e `publicar`) recodifica e reenvia os vídeos dela,
  porque o `publicar` anterior os apagou do bucket.
- `conferir` espera 410 (ou 404) nas chaves publicadas de entradas expiradas; qualquer outra resposta falha.
  Para os documentos abertos que ainda valem, ele também confere o cabeçalho `X-Link-Expires-At` da
  resposta 200: tem de ser igual ao `expires_at` do manifesto (e ausente nas entradas sem prazo). Se
  diferir, a falha aparece como `validade no site difere do manifesto (site: ..., manifesto: ...)`.
- O Worker responde 410 `Este link expirou.` depois do prazo e envia `X-Link-Expires-At: <expires_at>` nas
  respostas de sucesso de uma entrada com prazo. Os vídeos de uma entrada seguem a validade do documento dela.
- Entradas abertas criadas antes dessa mudança não têm prazo. Para aplicar um: `alterar ID --valido 1d` e
  `publicar` (só o JSON pequeno é reenviado; os vídeos não mudam).
- A prévia local (`preparar` e `visualizar`) **ignora** a validade. Por isso o plano de `preparar` pode listar
  entradas já expiradas que o `publicar` vai deixar de fora.

### 6.2 Retirar uma entrada

`remover` e depois `publicar`: os objetos saem do bucket e o link passa a dar 404 ("link indisponível").
Entradas **abertas** podem continuar abrindo por até 5 minutos para quem já as abriu (cache do navegador,
`public, max-age=300`, ou até o fim do cache se o prazo estiver mais perto). Mudar a visibilidade
(`alterar --aberta|--privada`) gera um novo link; o antigo para de funcionar depois do próximo `publicar`.

Para um vazamento, a saída é um link novo: `alterar ID --novo-link` e depois `publicar`. O comando gera outro
`share_id` mantendo visibilidade, câmeras, título e prazo; os objetos do link antigo são apagados no
`publicar` e podem seguir abrindo por até 5 minutos para quem já os abriu (cache do navegador). Combine com
uma validade curta (`--valido`) para limitar o estrago.

### 6.3 Limite de acessos por IP

O Worker não conta quem entra: sem login a pessoa não é identificável (vários celulares dividem o mesmo IP
por CGNAT, e uma aba anônima esquece os cookies). Contar visitantes exigiria estado novo (Durable Object
ou KV) e não foi feito. A proteção contra abuso é uma **regra de limite de taxa da Cloudflare** no hostname
do site, criada no painel ou pela API (não fica no repositório):

- Hostname: o do site (`viagens.example.com`, o mesmo do `hostname` do `config.json`).
- Chave: IP de origem + data center (colo).
- Período: 10 segundos; limite: 150 requisições; ação: bloquear por 10 segundos.

150 requisições em 10 s é folgado para um vídeo tocando com Range (o navegador faz poucas requisições por
segundo), e corta raspagem em massa. Observação honesta: num Worker com domínio personalizado, a regra
apareceu nos logs registrando bloqueios enquanto as requisições continuavam sendo atendidas. Trate a
regra como monitoramento (conferir no painel em **Security → Events**), e conte com a validade e com o
link novo para limitar um vazamento.

### 6.4 Tamanho dos vídeos

A transcodificação usa teto de 2,5 Mbps (`-maxrate 2500k -bufsize 5000k` sobre o CRF), o que dá cerca de
**1,1 GB por hora por câmera** (antes, uma viagem de 2,5 h pesava 7,1 GB numa câmera). A versão do cache
subiu para 3: o `publicar` seguinte recodifica uma vez o que já estava no cache.

## 7. Checklist manual

`conferir` automatiza parte disto (cabeçalhos de segurança, `/share-config.js` em modo de compartilhamento, `/robots.txt`, 404, `/p/` bloqueado sem
login, objetos abertos acessíveis e com Range). O restante é manual, num navegador:

**O `conferir` falha em `/p/` quando a resposta é o 403 do Worker em vez do redirecionamento para o login do Access** (aplicativo Access ausente ou que não cobre `/p`). Um `conferir` verde ainda não prova o login em si: o teste manual (item 4 abaixo) confirma o login por e-mail/Google e a lista de permitidos.

- [ ] Sem login (janela anônima): `/p/index.json`, `/p/<sid>.json` e um vídeo `/p/v/...` levam ao
  login do Access; nunca entregam conteúdo.
- [ ] O endereço `*.workers.dev` do Worker não responde (`workers_dev = false`).
- [ ] Um link aberto (`/#a-...`) abre sem login, o vídeo toca e dá para avançar/voltar.
- [ ] Um link privado abre o login; depois de entrar (PIN ou Google) a viagem toca.
- [ ] Amigo removido da política e com a sessão revogada é recusado.
- [ ] Uma entrada retirada responde 404 (abertas: após até 5 minutos).
- [ ] Uma entrada aberta com prazo vencido responde 410 "Este link expirou." (`conferir` também confere).
- [ ] A regra de limite de taxa (item 6.3) aparece no painel da Cloudflare para o hostname do site.
- [ ] Cabeçalhos presentes (`conferir`): CSP com `frame-ancestors 'none'`, `X-Robots-Tag: noindex`,
  HSTS, `X-Content-Type-Options: nosniff`.
- [ ] Safari/iPhone e Firefox tocam o vídeo (H.264 720p, sem áudio) e permitem avançar.

## 8. Custos e problemas comuns

**Custos:** R2 tem 10 GB grátis; acima disso cerca de US$ 0,015 por GB-mês (a saída de dados do R2
para a internet não é cobrada). O Cloudflare Access é grátis até 50 usuários. O Worker cabe no plano
gratuito para uso de poucos amigos.

| Sintoma | Causa provável | O que fazer |
| --- | --- | --- |
| `conferir`: FALHOU em `/p/...` com "veio 403 do Worker, não o login do Cloudflare Access" (ou o login nunca termina e `/p/...` continua dando 403) | O aplicativo Access não existe ou não cobre `/p`: sem ele o Worker responde 403 a toda requisição sem token | Conferir domínio `viagens.example.com` e caminho `/p` no aplicativo Access e rodar `conferir` de novo |
| `conferir`: FALHOU em `/p/...` com outro status | O que respondeu não é o Worker esperado (hostname errado no config, deploy antigo, rota ou domínio personalizado ausente) | Conferir `hostname` e rodar `implantar` |
| 403 em tudo de `/p/`, mesmo logado | `aud` ou domínio da equipe errados no config | Corrigir `access_aud`/`access_team_domain` e rodar `implantar` |
| `Configuração ... ainda tem o valor de exemplo` | Valor do modelo no `config.json` | Informar o valor real |
| `rclone não encontrado` | rclone ausente | Instalar ou definir `RCLONE` |
| `publicar` falha no meio | Rede ou credencial do R2 | Rodar `publicar` de novo (continua do que falta); conferir o remote com `rclone lsf <remote>:<bucket>` (o token restrito ao bucket não tem permissão para listar buckets, então `rclone lsd <remote>:` falha) |
| Vídeo toca mas não avança | Requisições Range não chegam ao Worker | Rodar `conferir` (testa Range nos abertos); rodar `implantar` para garantir o Worker atual |
| Login do amigo funciona mas depois de um tempo pede de novo | Sessão de 7 dias | Esperado |
| Amigo logado recebe 403 durante uma falha da Cloudflare | O Worker não consegue renovar as chaves de verificação (JWKS) | Ele reaproveita as chaves guardadas por até 24 h; depois disso `/p/` fecha (fail closed) até a renovação voltar |
