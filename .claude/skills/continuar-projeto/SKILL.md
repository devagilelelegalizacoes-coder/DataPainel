---
name: continuar-projeto
description: Use ao adicionar/alterar funcionalidades neste projeto APIBrasil (FastAPI + PostgreSQL) — novo tipo de consulta, telas, créditos, PDF, etc. Garante que a arquitetura e os padrões já estabelecidos sejam mantidos, sem reinventar ou quebrar o que já funciona. Acionar sempre que o pedido envolver "consulta", "crédito", "dashboard", "login", "PDF" ou qualquer arquivo em app/ ou apibrasil/ deste projeto.
---

# Continuar o projeto APIBrasil sem alterar a base

Este é um sistema web (FastAPI + Jinja2 + PostgreSQL) que consome a API da APIBrasil para consultas
veiculares, com login, sistema de créditos internos e histórico com página de detalhe + PDF.
A arquitetura já está definida e testada — **siga os padrões abaixo em vez de criar uma abordagem nova**.

## Stack e estrutura (não mudar)

- **Framework**: FastAPI (async), templates Jinja2 server-side (sem SPA/JS framework), sessão via
  `SessionMiddleware` (cookie assinado, `SESSION_SECRET_KEY` no `.env`).
- **Banco**: PostgreSQL 16 via `psycopg` 3 com pool (`psycopg_pool`), sem ORM. A conexão vem de `DATABASE_URL` no `.env`. Placeholders são `%s`. Migrações são feitas com
  `_ensure_column()` em [app/database.py](../../../app/database.py) — idempotente, roda no `startup`.
- **Ambiente**: `venv/` local. Ative com `./venv/Scripts/python.exe` (Windows). Rode o servidor com:
  ```
  ./venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
  ```
  Sempre em `run_in_background: true` — processos em foreground morrem ao fim da tool call.
- **Segredos**: tokens e chaves só em `.env` (nunca hardcode). `.env` está no `.gitignore`.

## Onde cada coisa vive

| Camada | Arquivo |
|---|---|
| Integração HTTP com a APIBrasil (por endpoint) | `apibrasil/<nome>.py` |
| Config/erros compartilhados da API | `apibrasil/base_nacional_v2.py` (`APIBrasilConfig`, `APIBrasilError`, `APIBrasilTimeoutError`) — reaproveitar, não duplicar |
| Registro dos tipos de consulta (**tabela no banco**, não dict fixo) | `app/consulta_types.py` (tabela `tipos_consulta`: nome, descrição, ícone, custo, `disponivel`, `campos_incluidos`) |
| Dispatcher que decide qual service chamar | `_executar_consulta()` em `app/routers/consultas.py` |
| Créditos (débito/estorno/histórico) | `app/credits.py` |
| Auth (bcrypt direto, **não passlib** — tem bug de compat com bcrypt 5.x) | `app/auth.py` |
| Formatação genérica de resultado (detalhe + PDF) | `app/consulta_formatter.py` |
| Geração de PDF | `app/pdf_report.py` |
| Schema PostgreSQL + seeds/migrações de `tipos_consulta` | `app/database.py` |
| Templates | `templates/*.html`, estende `base.html` |
| CSS único, tema claro/moderno, responsivo | `static/style.css` (variáveis em `:root`; paleta azul/verde/branco/cinza — `--primary` azul, `--secondary` verde, `--bg`/`--surface`/`--border` cinza/branco; breakpoints `@media (max-width: 900px)` tablet e `(max-width: 560px)` celular no final do arquivo — **todo componente novo precisa caber nesses dois breakpoints**, não só desktop) |
| Menu hambúrguer (navbar em tablet/celular) | `templates/base.html` (`#navbar-toggle`, `#navbar-menu`) + `static/style.css` (`.navbar-toggle`/`.navbar-menu`, ativado em `@media (max-width: 900px)`) |
| Painel admin de consultas (ativar/desativar/editar/criar/excluir cards) | `app/routers/admin.py`, `templates/admin_consultas.html` — restrito a `user.is_admin` |
| Painel admin de usuários (promover operador/admin) + relatório de operadores | `app/routers/admin.py` (`/admin/usuarios`, `/admin/operadores`), `app/auth.py` (`listar_usuarios`, `alternar_operador`, `alternar_admin`) |
| Fila de atendimento manual (consultas sem API) | `app/routers/operador.py`, `templates/operador.html`/`operador_atender.html` — restrito a `user.is_operador` ou `is_admin` |
| Chat interno cliente ↔ operador | `app/chat.py`, `app/routers/chat.py` (`/chat`, cliente), `app/routers/operador.py` (`/operador/chat`, inbox e conversa) |
| Pré-cadastro e aprovação de clientes | `app/auth.py` (`criar_pre_cadastro`, `aprovar_cadastro`, `rejeitar_cadastro`), `app/routers/auth.py` (`/registro`), `app/routers/operador.py` (`/operador/cadastros`) |
| Personalização (nome do sistema, logo login, favicon) | `app/config_sistema.py`, `app/routers/admin.py` (`/admin/config`), `templates/admin_config.html` |
| Templates Jinja2 compartilhados (registra `get_config()` como global) | `app/templates.py` — **todo router importa `templates` daqui, nunca instancia `Jinja2Templates` de novo** |
| Páginas legais estáticas | `templates/termos.html`, `templates/privacidade.html`, rotas em `app/routers/auth.py` |
| Preços diferenciados por segmento/cliente | `app/pricing.py` (`resolver_custo`), `app/routers/admin.py` (`/admin/precos`), `templates/admin_precos.html` |
| Pagamento (Mercado Pago Checkout Pro), compra livre de créditos | `app/payments.py`, `app/routers/creditos.py`, tabela `pagamentos` |
| Financeiro (faturamento, custo real na APIBrasil, lucro) | `app/financeiro.py`, `app/routers/admin.py` (`/admin/financeiro`), `templates/admin_financeiro.html` |
| Ajuste manual de créditos (auditado) | `app/credits.py` (`ajustar_creditos_manual`, `listar_ajustes_creditos`), `app/routers/admin.py` (`/admin/usuarios/{id}/creditos`), tabela `ajustes_creditos` |

## Padrão obrigatório: adicionar um novo tipo de consulta

Este é o fluxo **padrão do projeto** — qualquer nova consulta da APIBrasil deve seguir exatamente isto,
sem criar template ou lógica de exibição nova:

1. Criar `apibrasil/<nome_do_endpoint>.py` com uma classe `<Nome>Service`, reaproveitando
   `APIBrasilConfig`/`APIBrasilError`/`APIBrasilTimeoutError` de `apibrasil/base_nacional_v2.py`
   (não recriar essas classes). Seguir a mesma estrutura de `AgregadosPropriaService` como referência.
   Se o payload tiver campos aninhados (`extra`, `whitelabel`, `agrupados`...), tipar com
   `TypedDict(..., total=False)` na forma funcional quando as chaves do JSON tiverem hífen
   (`"proprietario-atual"` não é identificador Python válido).
2. **Testar primeiro em homolog** (`homolog=True`) antes de assumir o formato da resposta — o shape
   varia bastante entre endpoints (ver "Pegadinhas de resposta" abaixo) e só dá pra saber rodando de
   verdade.
3. Registrar o card em `app/database.py`: adicionar a entrada em `SEED_TIPOS_CONSULTA` (novas
   instalações) **e** uma chamada `_ensure_seed_row(conn, "<tipo_id>")` em `init_db()` (bancos já
   existentes) — sem isso o card não aparece pra quem já rodou o projeto antes. Preencher também
   `CAMPOS_INCLUIDOS["<tipo_id>"]` com um resumo em texto (uma linha por item, `\n` separado) do que a
   resposta real traz — isso vira a checklist visível no card em `/consultas`, então **precisa ser
   escrito depois do teste em homolog**, não antes (não adivinhar campos).
4. Adicionar um `if tipo_id == "...":` em `_executar_consulta()` (`app/routers/consultas.py`)
   chamando o novo service.
5. **Não criar template de detalhe nem lógica de PDF nova.** A página de detalhe
   (`templates/consulta_detalhe.html`) e o PDF (`app/pdf_report.py`) são genéricos — funcionam para
   qualquer JSON de resposta via `montar_view()` em `app/consulta_formatter.py` (recursivo, qualquer
   profundidade de aninhamento). Isso é padrão do projeto, confirmado explicitamente pelo usuário:
   **"todas as consultas precisa de uma página para mostrar a consulta, isso é padrão para o
   projeto"**.

### Pegadinhas de resposta já encontradas (conferir em todo endpoint novo)

- **Chave dos dados nem sempre é `"data"`.** O endpoint `veicular-agrupados` devolve os resultados
  numa chave literal com o nome do `tipo` (`body["veicular-agrupados"]`), não em `"data"`. Sem
  normalizar isso dentro do próprio service (`_handle_response` promovendo a chave certa para
  `"data"`), o formatador genérico cai no fallback e **vaza campos internos da resposta** (saldo,
  e-mail da conta) na tela e no PDF do cliente. Sempre conferir `list(resultado.keys())` no teste em
  homolog antes de dar como pronto.
- **HTTP 200 não significa sucesso.** A APIBrasil devolve erro de negócio com HTTP 200 e `"error": true`.
  Todo `_handle_response` deve chamar `verificar_erro_negocio(body, response.status_code)` (em
  `apibrasil/base_nacional_v2.py`) depois do `if not response.ok`, senão o cliente paga pela falha.
  Incluir o novo tipo em `TIPOS_APIBRASIL` de `tests/test_cobranca_apibrasil.py`.
- **`whitelabel` às vezes é obrigatório mesmo "opcional" na doc.** `analitico-veicular` e
  `relatorio-veicular` retornam `400 "whitelabel deve ser objeto"` se o campo vier ausente ou `{}`.
  Sempre mandar um `DEFAULT_WHITELABEL` preenchido (empresa, cores, etc.) quando o caller não
  especificar um customizado — ver `apibrasil/analitico_veicular.py` como referência.
- Vários endpoints (`analitico-veicular`, `relatorio-veicular`) retornam `content` (JSON aninhado) +
  `pdf` (link do relatório hospedado pela própria APIBrasil) em vez de campos estruturados soltos —
  isso é normal e o formatador genérico já lida bem.

## Consultas manuais (sem API — atendidas por operador humano)

Nem toda consulta tem endpoint na APIBrasil (ex: "Score Veicular"). Para essas, o card em
`tipos_consulta` tem `manual=1` — nesse caso `consultas_submit()` **não chama nenhum service**, só
debita os créditos e grava a consulta com `status="pendente"`. O cliente vê "aguardando um operador"
na mesma `consulta_detalhe.html` de sempre (branch por status, não template novo).

- Fila em `/operador`: lista pedidos `status='pendente' AND operador_id IS NULL`. "Puxar" é um
  `UPDATE ... WHERE status='pendente' AND operador_id IS NULL` com checagem de `rowcount == 1`
  (`reivindicar_consulta()` em `app/credits.py`) — é assim que se evita dois operadores pegando o
  mesmo pedido; não trocar por um `SELECT` seguido de `UPDATE` separado (condição de corrida).
- Aviso sonoro é só Web Audio API (`OscillatorNode` gerado em JS, sem arquivo de áudio) — não precisa
  de websocket/SSE pra esse volume. **O polling roda em `base.html`, global, para todo usuário
  `is_operador`/`is_admin`, em qualquer página do sistema — não só em `/operador`.** Isso foi uma
  correção depois que o operador não recebia aviso porque a tela `/operador` não estava aberta no
  navegador (o polling antigo vivia só dentro de `templates/operador.html`, então só funcionava com
  aquela aba especificamente aberta). O script global usa `localStorage` (chave
  `operador_fila_ids_conhecidos`) para lembrar quais IDs já eram conhecidos **entre navegações de
  página** (uma variável JS comum se perderia a cada `location.reload()`/troca de página) e só bipa
  em IDs realmente novos — nunca bipar no primeiro carregamento (`localStorage.getItem(CHAVE_IDS) ===
  null` é o sinal de "ainda não tenho baseline", não "fila vazia"; comparar por `.size === 0` está
  errado, dispara falso-positivo depois que a fila esvazia uma vez). O badge de contagem no link
  "Operador" da navbar (`#nav-badge-fila`) é atualizado pelo mesmo script, e a página `/operador` só
  recebe `reload()` automático quando o usuário já está nela. `templates/operador.html` não tem mais
  polling próprio — depender do script global em `base.html` para não duplicar fetch/beep.
- Conclusão aceita observação em texto e/ou upload de arquivo. **Arquivo é comprimido com
  `gzip.compress()` antes de virar BYTEA no PostgreSQL** (colunas `anexo_blob`/`anexo_nome`/`anexo_tipo`/
  `anexo_tamanho_original` em `consultas`) e descomprimido só na hora do download
  (`/consultas/historico/{id}/anexo`) — manter essa compressão em qualquer novo tipo de anexo, é o
  que evita o banco inchar.
- Resultado do atendimento manual vira `resultado_json = {"data": {...}}` como qualquer outro tipo
  (`observacao_operador`, `documento_anexado`), então cai automaticamente no formatador/PDF genérico
  sem código extra.
- Se o operador não conseguir atender, `marcar_consulta_manual_erro()` **estorna os créditos do
  cliente automaticamente** (mesma regra do fluxo automático) — nunca deixar o cliente pagar por um
  pedido não atendido.
- Promover usuário a operador é em `/admin/usuarios` (`is_operador`, coluna separada de `is_admin`
  — um admin já acessa `/operador` por bypass, mas só aparece no relatório de
  `/admin/operadores` quem tem `is_operador=1` de verdade).

## Documentos exigidos do cliente por tipo de consulta

Além dos `campos_incluidos` (o que a consulta *traz*), o admin pode configurar
`tipos_consulta.documentos_exigidos` (texto separado por vírgula, ex: `"RG, CPF, Comprovante de
residência"`) — o que o cliente *precisa enviar* antes de confirmar a consulta. Limite de
**5 documentos** (`MAX_DOCUMENTOS_EXIGIDOS` em `app/consulta_types.py`); `_limitar_documentos_exigidos()`
corta silenciosamente qualquer item além do 5º ao salvar — não remover esse corte.

- No modal de `/consultas` (`templates/consultas.html`), `abrirModal()` recebe
  `tipo.lista_documentos_exigidos` (lista Jinja serializada com `|tojson`) e gera dinamicamente um
  `<input type="file" name="documento_1">` … `documento_5` — um por documento exigido, na mesma
  ordem da lista. **A ordem importa**: o back-end faz `zip(tipo.lista_documentos_exigidos,
  [documento_1..5])` para casar nome do documento com arquivo enviado.
- `consultas_submit()` em `app/routers/consultas.py` só entrega o trabalho a `_processar_consulta()`
  numa thread (`run_in_threadpool`). **Nunca chamar o fornecedor ou o banco direto numa rota `async`**:
  a espera trava o site para todos os usuários. `_processar_consulta()` valida que todos os documentos exigidos foram enviados **antes** de debitar
  créditos — se faltar algum, nem debita nem chama a API. Isso vale tanto para consultas manuais
  quanto automáticas (o requisito de documento não depende de `tipo.manual`).
- Arquivos vão para a tabela `consulta_documentos` (não nas colunas `anexo_*` de `consultas`, que são
  do *resultado* do operador) — comprimidos com gzip igual a todo outro anexo do projeto.
  `listar_documentos_consulta()`/`salvar_documento_consulta()`/`get_documento_consulta()` em
  `app/credits.py`.
- Cliente baixa em `/consultas/historico/{id}/documentos/{doc_id}` (dono da consulta), operador baixa
  em `/operador/{id}/documentos/{doc_id}` (só o operador dono do atendimento) — para imprimir antes
  de executar o serviço. Mesma exibição em `consulta_detalhe.html` e `operador_atender.html`
  (`documentos-lista`).

### Validação e entrega de arquivos enviados

Todo upload de documento passa por `ler_documento()` e toda entrega passa por `resposta_documento()`,
em `app/documentos.py`. **Nunca usar `arquivo.content_type` nem a extensão para decidir o tipo**: quem
envia escolhe os dois, e um HTML servido inline roda com a sessão do operador. Só PDF, JPG, PNG e WEBP
são aceitos, conferidos pelo conteúdo, e a validação acontece antes de debitar créditos. Arquivo antigo
de outro tipo só pode ser baixado. Testes em `tests/test_documentos.py`.

## Pré-cadastro e aprovação de clientes (agências/despachantes)

Serviço é fechado: só agências de veículos e despachantes usam. `/registro` **não cria conta ativa**
— cria um usuário com `status='pendente'`, 0 créditos, exige `tipo_profissional`
(despachante/agência), `cnpj_ou_carteirinha` e upload de um documento comprobatório (gzip-compresso
igual ao anexo de consulta manual, mesma lógica de `TAMANHO_MAX_*` + decompressão sob demanda). O
usuário só consegue logar depois que um operador ou admin aprova (`aprovar_cadastro()` credita 10
créditos iniciais e muda status para `'aprovado'`) em `/operador/cadastros`. `login_submit()` checa
`user["status"]` e bloqueia com mensagem específica se `pendente` ou `rejeitado` (`motivo_rejeicao`
é exibido). **Exceção**: o primeiro usuário do sistema (bootstrap) sempre nasce `is_admin=1` e
`status='aprovado'`, senão ninguém consegue logar para aprovar os demais — não remover esse caso
especial em `criar_pre_cadastro()`/`create_user()`.

Aceite de termos é obrigatório no cadastro (`aceite_termos` checkbox, salvo como timestamp em
`aceite_termos_em`) — página não deixa passar sem marcar. `/termos` e `/privacidade` são páginas
estáticas públicas (sem exigir login), linkadas no rodapé de `base.html` e no formulário de
registro.

`/operador/cadastros` mostra **duas** listas: pendentes (`listar_cadastros_pendentes()`,
`status='pendente'`) e rejeitados (`listar_cadastros_rejeitados()`, `status='rejeitado'`, com o
`motivo_rejeicao` visível e botão "Reaprovar"). **Já aconteceu de um cliente resolver o motivo da
rejeição e o operador não conseguir liberar o acesso** — o bug era que a tela só listava
`status='pendente'`, então depois de rejeitado o usuário desaparecia da tela pra sempre, sem
nenhuma forma de reaprová-lo. `aprovar_cadastro()` já era (e continua sendo) seguro pra chamar em
cima de um usuário `rejeitado`, não só `pendente` — ele só faz `UPDATE ... SET status='aprovado'`
sem checar o status atual, então "reaprovar" é literalmente o mesmo botão/rota que aprovar da
primeira vez. Ao adicionar uma tela nova de listagem de cadastro, sempre pensar nos **estados
terminais** (aqui: `rejeitado`) e garantir que exista um caminho de volta, não só o caminho de ida.

**Cuidado com ordem de rotas**: `/operador/cadastros` e as sub-rotas precisam estar declaradas
**antes** de `/operador/{consulta_id}` em `app/routers/operador.py`, senão o FastAPI casa
`"cadastros"` como `consulta_id` e quebra com 422 — já aconteceu uma vez, não mover as rotas
estáticas para depois das rotas com path param.

## Personalização (nome do sistema, logo, favicon)

Nome do sistema, logo da tela de login e favicon ficam em `configuracoes_sistema` (linha única,
`id=1`), editáveis pelo admin em `/admin/config`. Imagens são gzip-comprimidas antes de virar BLOB
(mesmo padrão dos anexos) e servidas via `/config/logo-login` e `/config/favicon` (rotas **públicas**,
sem autenticação — precisam carregar antes do login).

Todo template usa `{{ get_config().nome_sistema }}` no `<title>` e na navbar, e
`{% if get_config().tem_favicon %}` para o `<link rel="icon">`. Isso só funciona porque
`app/templates.py` registra `get_config` como global do Jinja (`templates.env.globals["get_config"]
= get_configuracoes`) — **todo router deve importar `templates` de `app.templates`, nunca criar sua
própria instância `Jinja2Templates(directory="templates")`**, senão o global não existe e o template
quebra com `UndefinedError`.

## Chat interno (cliente ↔ operadores)

Um canal de suporte **por cliente**, não por consulta — é uma conversa contínua entre aquele
cliente e "a equipe" (qualquer operador pode ler/responder, não é 1:1 fixo com um operador
específico). Tabela `mensagens_chat` (`cliente_id`, `autor_id`, `autor_tipo` 'cliente'/'operador',
`lida_pelo_cliente`, `lida_pelo_operador`).

- Cliente: `/chat` (ver + enviar, `app/routers/chat.py`). Ao abrir a página, `marcar_lidas(user_id,
  "cliente")` já zera o contador — não precisa de botão "marcar como lida".
- Operador: `/operador/chat` lista uma conversa por cliente que já trocou mensagem
  (`listar_conversas()`, com contagem de não lidas e ordenada pela mais recente), `/operador/chat/{
  cliente_id}` abre a conversa e marca como lida pelo operador. **Qualquer** operador/admin pode
  responder qualquer cliente — não existe atribuição fixa tipo `operador_id` como nas consultas
  manuais, é por design (é suporte geral, não uma fila com "puxar").
- Atualização é só polling (6s, mesmo padrão do resto do projeto — não usar websocket/SSE):
  `/chat/api/status` e `/operador/chat/api/nao-lidas` / `/operador/chat/{cliente_id}/api/status`
  retornam contagens; JS recarrega a página se o total mudou. Operador ganha o mesmo bipe
  (`OscillatorNode`) da fila de consultas manuais quando chega mensagem nova não lida.
- Badge de não lidas na navbar (`base.html`) vem de `get_chat_nao_lidas(user)`, registrado como
  global do Jinja em `app/templates.py` — mesma técnica do `get_config()`. Calcula diferente por
  papel: cliente vê não lidas só dele, operador/admin vê `contar_conversas_nao_lidas()` (conversas
  com pelo menos 1 mensagem de cliente não lida), não soma de mensagens.
- **Cuidado com ordem de rotas** (mesma pegadinha das consultas manuais): `/operador/chat`,
  `/operador/chat/api/nao-lidas` e `/operador/chat/{cliente_id}/api/status` estão todas registradas
  **antes** de `/operador/{consulta_id}` em `operador.py` — segmentos com contagem diferente não
  colidem entre si, mas todas precisam continuar antes da rota genérica de path param único.
- Botão flutuante (`.chat-fab` em `base.html`, dentro do mesmo bloco `{% if user %}` da navbar,
  então reaproveita `path` e `nao_lidas` já calculados ali) aparece em **toda página do sistema**
  para os dois papéis — aponta para `/operador/chat` se `is_operador`/`is_admin`, senão `/chat`.
  Fica escondido só quando o usuário já está na própria página de chat (`path.startswith(chat_url)`)
  para não sobrepor a caixa de mensagens. Mesmo badge vermelho (`nav-badge`) da navbar, reaproveitado
  com a classe extra `.chat-fab-badge` só para o posicionamento absoluto no canto do botão.

## Cards visíveis por segmento (despachante x agência)

Além do preço, o admin pode restringir **quais cards aparecem** para cada segmento profissional em
`tipos_consulta.segmentos_visiveis` (texto separado por vírgula: `"despachante"`, `"agencia"` ou
ambos). **Vazio = visível para todos** (comportamento padrão, não quebra cards já existentes).
`ConsultaType.visivel_para(tipo_profissional)` faz a checagem — usar sempre esse método, não
comparar `segmentos_visiveis` na mão.

- `/consultas` (GET e o re-render de erro no POST) filtra `listar_consulta_types()` com
  `t.visivel_para(user["tipo_profissional"])` **antes** de passar `tipos` pro template — o card nem
  aparece pra quem não pode ver.
- `consultas_submit()` faz a mesma checagem no servidor e responde `403` se o segmento não bate —
  **necessário mesmo com o filtro na listagem**, porque o cliente pode montar o POST direto pra
  `/consultas/{tipo_id}` sem passar pela tela (o formulário escondido não é proteção suficiente).
- Formulário de admin usa checkboxes `name="segmentos"` (lista, `Form(list[str])`) — junta com
  `",".join(segmentos)` antes de salvar. Editar um card e desmarcar os dois libera de novo pra todos.

## Preços diferenciados por segmento e por cliente

`tipo.custo_creditos` é só o preço **padrão** do card. O preço real cobrado de um usuário vem de
`resolver_custo(user, tipo)` em `app/pricing.py`, com prioridade:
**contrato individual do cliente (`precos_clientes`) > preço do segmento (`precos_segmento`,
por `tipo_profissional`) > `tipo.custo_creditos` padrão**. `consultas_submit()` já usa
`resolver_custo()` para o débito real — **nunca voltar a usar `tipo.custo_creditos` direto no
débito**, senão contratos especiais deixam de valer. A tela de `/consultas` também precisa exibir
o preço resolvido (`resolver_custos(user, tipos)`, passado como dict `precos` para o template) para
o cliente ver o valor que ele realmente paga, não o padrão do card.

Gerenciado em `/admin/precos` (dois formulários independentes: segmento e cliente, cada um com
tabela de overrides existentes + botão remover). `definir_preco_segmento()`/`definir_preco_cliente()`
usam `INSERT ... ON CONFLICT ... DO UPDATE` (upsert) nas chaves primárias compostas
`(tipo_profissional, tipo_consulta_id)` / `(user_id, tipo_consulta_id)` — reaproveitar esse padrão
para qualquer tabela de override futura em vez de fazer SELECT-then-INSERT/UPDATE separado.

## Compra de créditos e Financeiro (1 crédito = R$ 1,00)

**Não existem mais pacotes fixos de crédito** (`app/credit_packages.py` foi removido). Em
`/creditos`, o cliente digita a quantidade de créditos que quer (`quantidade`, 1 a 10000) e paga
exatamente esse valor em reais — `CREDITO_CENTAVOS = 100` em `app/payments.py` é a única constante
de conversão, sem desconto por volume. `registrar_pagamento_pendente()`/`criar_preferencia()`
recebem `creditos: int` direto, não mais um `PacoteCredito`. A coluna `pagamentos.pacote_id`
continua existindo no schema (não vale a pena migrar), mas agora sempre recebe o valor fixo
`'avulso'`.

Além do preço que o cliente paga (`custo_creditos`), cada card em `tipos_consulta` também guarda
`custo_apibrasil_centavos` — o que **essa consulta custa de verdade na APIBrasil** (definido pelo
admin em `/admin/consultas`, campo "Custo real na APIBrasil (R$)"). Esse custo é só para calcular
lucro, nunca afeta o que o cliente paga. É gravado como **snapshot** em `consultas.custo_apibrasil_
centavos` no momento da execução bem-sucedida (só para o caminho automático/API em
`consultas.py`, não para consultas manuais — atendimento manual não chama a APIBrasil, então não
tem esse custo). Snapshotar em vez de só olhar o valor atual do card evita que uma alteração de
preço no futuro distorça o financeiro de consultas já executadas.

`/admin/financeiro` (`app/financeiro.py`) cruza isso: total faturado (soma de `pagamentos` com
`status='aprovado'`) menos total custo APIBrasil (soma de `consultas.custo_apibrasil_centavos` com
`status='sucesso'`) = lucro estimado. Também mostra margem por tipo de consulta e total de créditos
em aberto (soma de `users.credits` — é dinheiro já recebido mas ainda não "consumido"). Receita por
tipo usa `consultas.custo_creditos` (o que foi cobrado de verdade, já considerando `resolver_custo()`
— preços especiais por segmento/cliente já refletem aqui automaticamente), não o `custo_creditos`
padrão do card.

## Cobrança do orçamento veicular

O preço é o do card `orcamento-veicular` (vale `resolver_custo()`), mas o fluxo é o de `/orcamento`.
Só placa nova é cobrada: a que não tem orçamento `concluido` ou `parcial`. O débito e a devolução ficam
em `app/orcamento.py`, na mesma transação da mudança de status. Novo status final sem resultado precisa
devolver os créditos.

## Sistema de créditos (não mudar o fluxo)

- Custo é definido por tipo em `ConsultaType.custo_creditos` (não existe mais constante global fixa) —
  mas o valor efetivamente cobrado de um usuário específico passa por `resolver_custo()` (ver acima).
- Fluxo em `consultas_submit`: debita créditos **antes** de chamar a API → se a API falhar
  (`APIBrasilError`), estorna automaticamente e grava a consulta como `status="erro"` com
  `custo_creditos=0`. Se `debitar_creditos` já falhar por saldo insuficiente, não chama a API e não
  grava nada. Manter esse comportamento em qualquer novo tipo.
- Todo `registrar_consulta()` de sucesso deve salvar `resultado_json` (JSON completo) — é o que
  alimenta a página de detalhe e o PDF depois.

## Coisas já resolvidas — não reintroduzir o bug

- `passlib` com `bcrypt` 5.x quebra (`ValueError: password cannot be longer than 72 bytes` por bug de
  detecção de versão). Usar `bcrypt` diretamente (já está assim em `app/auth.py`).
- `Jinja2Templates.TemplateResponse()` nesta versão do Starlette exige `request` como **primeiro
  argumento posicional**: `templates.TemplateResponse(request, "nome.html", {...})`. A forma antiga
  (`{"request": request, ...}` como dict único) quebra com `TypeError: unhashable type: 'dict'`.
- Servidor uvicorn iniciado com `&` numa Bash tool call morre quando a tool call termina — sempre usar
  `run_in_background: true` no Bash tool, não `&` manual.
- **Crédito de pagamento Mercado Pago dependia só do navegador do cliente voltar em
  `/creditos/retorno`** (`criar_preferencia()` em `app/payments.py` não mandava `notification_url`
  na preferência, então o Mercado Pago nunca chamava `/creditos/webhook` — se o cliente fechasse a
  aba, o navegador falhasse no redirect, ou o pagamento fosse aprovado depois de o cliente já ter
  saído da página, o crédito nunca era adicionado, mesmo com o pagamento aprovado no MP). Corrigido
  adicionando `notification_url` junto com `auto_return` (mesma condição: só quando `APP_BASE_URL`
  é `https://`, senão o Mercado Pago não consegue chamar de volta um endereço local). O webhook
  (server-to-server) é a fonte de verdade; `/creditos/retorno` é só a confirmação visual — **não
  remover o `notification_url`**, senão volta a depender só do navegador do cliente.
- Para casos que escaparem mesmo assim (ou pagamentos antigos já perdidos), existe ajuste manual de
  créditos em `/admin/usuarios` — todo ajuste fica registrado em `ajustes_creditos` (quem ajustou,
  quanto, motivo) para auditoria; `ajustar_creditos_manual()` nunca deixa o saldo ficar negativo.

## Testando sem gastar créditos reais da APIBrasil

A conta tem saldo real limitado — já foi zerada mais de uma vez testando a mesma placa repetidamente.
Para validar UI/PDF sem chamar a API de verdade, inserir um resultado de exemplo direto no PostgreSQL
(`resultado_json` com um payload plausível) em vez de repetir consultas reais. Só chamar a API de
verdade quando o teste exigir validar a integração em si. **Para testar fluxos que não são sobre a
API em si** (créditos, preços, permissões, upload de documento) — usar sempre um tipo `manual=1`
(ex: `score-veicular`) no teste ponta a ponta, nunca um tipo automático (`base-nacional-v2`, etc.):
já aconteceu de um teste de preços acabar chamando a API de verdade sem querer e gastando 1 crédito
real, só porque o tipo escolhido para o teste tinha `manual=0`.
