import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pool: ConnectionPool | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    credits INTEGER NOT NULL DEFAULT 0,
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_operador INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'aprovado',
    tipo_profissional TEXT,
    cnpj_ou_carteirinha TEXT,
    documento_blob BYTEA,
    documento_nome TEXT,
    documento_tipo TEXT,
    aceite_termos_em TEXT,
    motivo_rejeicao TEXT,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now()))
);

CREATE TABLE IF NOT EXISTS configuracoes_sistema (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    nome_sistema TEXT NOT NULL DEFAULT 'DataPainel',
    logo_login_blob BYTEA,
    logo_login_tipo TEXT,
    favicon_blob BYTEA,
    favicon_tipo TEXT
);

CREATE TABLE IF NOT EXISTS tipos_consulta (
    id TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    descricao TEXT NOT NULL DEFAULT '',
    icone TEXT NOT NULL DEFAULT '🔍',
    custo_creditos INTEGER NOT NULL DEFAULT 1,
    campo_label TEXT NOT NULL DEFAULT 'Placa',
    campo_placeholder TEXT NOT NULL DEFAULT 'Ex: ABC1234',
    disponivel INTEGER NOT NULL DEFAULT 1,
    campos_incluidos TEXT NOT NULL DEFAULT '',
    manual INTEGER NOT NULL DEFAULT 0,
    documentos_exigidos TEXT NOT NULL DEFAULT '',
    segmentos_visiveis TEXT NOT NULL DEFAULT '',
    custo_apibrasil_centavos INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now()))
);

CREATE TABLE IF NOT EXISTS fornecedores (
    id SERIAL PRIMARY KEY,
    nome TEXT NOT NULL,
    base_url TEXT NOT NULL,
    auth_tipo TEXT NOT NULL DEFAULT 'bearer',
    auth_nome TEXT NOT NULL DEFAULT '',
    token_cifrado TEXT NOT NULL,
    timeout_segundos INTEGER NOT NULL DEFAULT 60,
    ativo INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now()))
);

CREATE TABLE IF NOT EXISTS api_chaves (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users (id),
    nome TEXT NOT NULL DEFAULT '',
    prefixo TEXT NOT NULL,
    chave_hash TEXT NOT NULL UNIQUE,
    criada_por INTEGER NOT NULL REFERENCES users (id),
    ultimo_uso_em TIMESTAMP(0),
    revogada_em TIMESTAMP(0),
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now()))
);

CREATE TABLE IF NOT EXISTS api_pedidos (
    user_id INTEGER NOT NULL REFERENCES users (id),
    referencia TEXT NOT NULL,
    tipo TEXT NOT NULL,
    valor TEXT NOT NULL,
    consulta_id INTEGER,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    PRIMARY KEY (user_id, referencia)
);

CREATE TABLE IF NOT EXISTS precos_segmento (
    tipo_profissional TEXT NOT NULL,
    tipo_consulta_id TEXT NOT NULL,
    custo_creditos INTEGER NOT NULL,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    PRIMARY KEY (tipo_profissional, tipo_consulta_id),
    FOREIGN KEY (tipo_consulta_id) REFERENCES tipos_consulta (id)
);

CREATE TABLE IF NOT EXISTS precos_clientes (
    user_id INTEGER NOT NULL,
    tipo_consulta_id TEXT NOT NULL,
    custo_creditos INTEGER NOT NULL,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    PRIMARY KEY (user_id, tipo_consulta_id),
    FOREIGN KEY (user_id) REFERENCES users (id),
    FOREIGN KEY (tipo_consulta_id) REFERENCES tipos_consulta (id)
);

CREATE TABLE IF NOT EXISTS mensagens_chat (
    id SERIAL PRIMARY KEY,
    cliente_id INTEGER NOT NULL,
    autor_id INTEGER NOT NULL,
    autor_tipo TEXT NOT NULL,
    mensagem TEXT NOT NULL,
    lida_pelo_cliente INTEGER NOT NULL DEFAULT 0,
    lida_pelo_operador INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    FOREIGN KEY (cliente_id) REFERENCES users (id),
    FOREIGN KEY (autor_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS ajustes_creditos (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    admin_id INTEGER NOT NULL,
    valor INTEGER NOT NULL,
    motivo TEXT NOT NULL,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    FOREIGN KEY (user_id) REFERENCES users (id),
    FOREIGN KEY (admin_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS pagamentos (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    pacote_id TEXT NOT NULL,
    creditos INTEGER NOT NULL,
    valor_centavos INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pendente',
    mp_preference_id TEXT,
    mp_payment_id TEXT,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    FOREIGN KEY (user_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS consultas (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    tipo TEXT NOT NULL DEFAULT 'base-nacional-v2',
    placa TEXT NOT NULL,
    custo_creditos INTEGER NOT NULL,
    status TEXT NOT NULL,
    resultado_resumo TEXT,
    resultado_json TEXT,
    erro_mensagem TEXT,
    operador_id INTEGER,
    atendido_em TIMESTAMP(0),
    concluido_em TIMESTAMP(0),
    anexo_blob BYTEA,
    anexo_nome TEXT,
    anexo_tipo TEXT,
    anexo_tamanho_original INTEGER,
    custo_apibrasil_centavos INTEGER,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    FOREIGN KEY (user_id) REFERENCES users (id),
    FOREIGN KEY (operador_id) REFERENCES users (id)
);
CREATE TABLE IF NOT EXISTS consulta_documentos (
    id SERIAL PRIMARY KEY,
    consulta_id INTEGER NOT NULL,
    nome_documento TEXT NOT NULL,
    arquivo_nome TEXT NOT NULL,
    arquivo_tipo TEXT,
    arquivo_blob BYTEA NOT NULL,
    tamanho_original INTEGER,
    created_at TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    FOREIGN KEY (consulta_id) REFERENCES consultas (id)
);

CREATE TABLE IF NOT EXISTS placas_identificacao (
    placa TEXT PRIMARY KEY,
    renavam TEXT NOT NULL,
    chassi TEXT,
    dados_json TEXT NOT NULL DEFAULT '{}',
    atualizado_em TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now()))
);

CREATE TABLE IF NOT EXISTS orcamentos (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    placa TEXT NOT NULL,
    renavam TEXT,
    chassi TEXT,
    documento TEXT,
    status TEXT NOT NULL DEFAULT 'executando',
    etapas_json TEXT NOT NULL DEFAULT '{}',
    resultado_json TEXT NOT NULL DEFAULT '{}',
    mensagem TEXT,
    criado_em TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    finalizado_em TIMESTAMP(0),
    FOREIGN KEY (user_id) REFERENCES users (id)
);

CREATE INDEX IF NOT EXISTS idx_orcamentos_placa_status ON orcamentos (placa, status);

CREATE TABLE IF NOT EXISTS assinatura_pedidos (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    titulo TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    token_cifrado BYTEA NOT NULL,
    status TEXT NOT NULL DEFAULT 'aberto',
    expira_em TIMESTAMP(0) NOT NULL,
    tentativas INTEGER NOT NULL DEFAULT 0,
    bloqueado_ate TIMESTAMP(0),
    criado_em TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now())),
    concluido_em TIMESTAMP(0),
    FOREIGN KEY (user_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS assinatura_signatarios (
    id SERIAL PRIMARY KEY,
    pedido_id INTEGER NOT NULL REFERENCES assinatura_pedidos (id) ON DELETE CASCADE,
    ordem INTEGER NOT NULL,
    nome_cifrado BYTEA NOT NULL,
    cpf_cifrado BYTEA NOT NULL,
    status TEXT NOT NULL DEFAULT 'pendente',
    aceito_em TIMESTAMP(0),
    assinado_em TIMESTAMP(0),
    observacao TEXT
);

CREATE TABLE IF NOT EXISTS assinatura_arquivos (
    id SERIAL PRIMARY KEY,
    pedido_id INTEGER NOT NULL REFERENCES assinatura_pedidos (id) ON DELETE CASCADE,
    signatario_id INTEGER,
    conteudo BYTEA NOT NULL,
    criado_em TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now()))
);

CREATE TABLE IF NOT EXISTS assinatura_eventos (
    id SERIAL PRIMARY KEY,
    pedido_id INTEGER NOT NULL,
    evento TEXT NOT NULL,
    ator TEXT NOT NULL,
    ip TEXT,
    criado_em TIMESTAMP(0) NOT NULL DEFAULT (timezone('utc', now()))
);
"""

SCHEMA_STATEMENTS = [stmt.strip() for stmt in SCHEMA.split(";") if stmt.strip()]


def get_pool() -> ConnectionPool:
    """Pool de conexões PostgreSQL. Criado sob demanda para que o .env já esteja carregado."""
    global _pool
    if _pool is None:
        url = os.getenv("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL não configurado no ambiente (.env)")
        _pool = ConnectionPool(
            url,
            min_size=1,
            max_size=10,
            kwargs={"row_factory": dict_row},
            open=True,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def db_session():
    """Entrega uma conexão com transação: commit ao sair sem erro, rollback em caso de exceção."""
    with get_pool().connection() as conn:
        yield conn


def _ensure_column(conn: psycopg.Connection, table: str, column: str, ddl: str) -> None:
    # Idempotente nativamente no PostgreSQL. 'column' fica na assinatura por compatibilidade com as chamadas existentes.
    conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {ddl}")


SEED_TIPOS_CONSULTA = [
    (
        "base-nacional-v2",
        "Base Nacional V2",
        "Dados completos do veículo, restrições e histórico junto à base nacional.",
        "🚗",
        13,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "nacional",
        "Base Nacional",
        "Veículo, restrições, comunicação de venda e gravame comercial (financiamento).",
        "📋",
        5,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "estadual",
        "Base Estadual",
        "Dados do veículo junto à base estadual de trânsito.",
        "🏛️",
        10,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "gravame",
        "Gravame",
        "Consulta de gravame (financiamento/alienação) vinculado à placa.",
        "🔒",
        11,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "analitico-veicular",
        "Analítico Veicular",
        "Relatório completo: FIPE, proprietário atual, histórico de KM, RENAJUD, RENAINF, roubo/furto e recall.",
        "🧾",
        49,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "relatorio-veicular",
        "Veicular Relatório",
        "Relatório em PDF com dados do veículo, FIPE e proprietário atual, com identidade visual personalizável.",
        "📄",
        4,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "veicular-agrupados",
        "Veicular Agrupados",
        "Consulta combinada: agregados própria, FIPE e proprietário atual em uma única chamada.",
        "📦",
        6,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "agregados-propria",
        "Agregados Própria",
        "Consulta de veículos agregados à frota própria vinculados à placa.",
        "🚚",
        1,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "score-veicular",
        "Score Veicular",
        "Pontuação de risco do veículo com base em histórico de sinistros.",
        "📊",
        4,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "codigo-seguranca-atpve",
        "Código de Segurança ATPV-e",
        "Código de segurança do ATPV-e (venda digital) do veículo, informado por um operador.",
        "🔐",
        4,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "codigo-seguranca-crlv",
        "Código de Segurança CRLV",
        "Código de segurança do CRLV do veículo, informado por um operador.",
        "🔐",
        4,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "leilao",
        "Histórico de Leilão",
        "Verifica se o veículo já passou por leilão e detalhes do lote.",
        "🔨",
        4,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "csv-completa",
        "Multas RENAINF e Comunicação de Venda",
        "Relatório do veículo pela placa: dados do veículo, proprietário atual, comunicação de venda, multas Renainf e bloqueios Renajud.",
        "🛡️",
        16,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        "apiplacas-completa",
        "Consulta Completa (API Placas)",
        "Dados básicos, motor, chassi e Renavam do veículo em uma única consulta.",
        "🚙",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "apiplacas-basico-fipe",
        "Básico + FIPE (API Placas)",
        "Dados básicos do veículo com valor de referência FIPE.",
        "💲",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "apiplacas-fipe",
        "Tabela FIPE (API Placas)",
        "Valor de referência FIPE do veículo e histórico de preços.",
        "📈",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "apiplacas-basico",
        "Básico (API Placas)",
        "Dados básicos do veículo: marca/modelo, cor, ano, município e UF.",
        "🪪",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "apiplacas-chassi",
        "Chassi (API Placas)",
        "Número do chassi do veículo vinculado à placa.",
        "🔢",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "apiplacas-renavam",
        "Renavam (API Placas)",
        "Número do Renavam do veículo vinculado à placa.",
        "🆔",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "apiplacas-motor",
        "Motor (API Placas)",
        "Número do motor do veículo vinculado à placa.",
        "⚙️",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "apiplacas-motor-chassi",
        "Motor + Chassi (API Placas)",
        "Números do motor e do chassi do veículo vinculados à placa.",
        "🔧",
        1,
        "Placa",
        "Ex: ABC1234",
        0,
    ),
    (
        "debitos-v4",
        "Débitos e Multas",
        "Consulta de IPVA, licenciamento, multas e outros débitos em aberto vinculados à placa.",
        "💰",
        6,
        "Placa",
        "Ex: ABC1234",
        1,
    ),
    (
        # Executado em /orcamento, não em /consultas. Preço 0 = gratuito até o admin definir o valor.
        "orcamento-veicular",
        "Orçamento Veicular",
        "Levanta débitos, multas, IPVA e taxas do veículo e calcula o total obrigatório. Cobrado só em placa nova.",
        "🧮",
        0,
        "Placa",
        "Ex: ABC1D23",
        1,
    ),
]


def _seed_tipos_consulta(conn: psycopg.Connection) -> bool:
    """Devolve True só numa instalação nova, quando a tabela estava vazia."""
    total = conn.execute("SELECT COUNT(*) AS n FROM tipos_consulta").fetchone()["n"]
    if total > 0:
        return False
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO tipos_consulta
                (id, nome, descricao, icone, custo_creditos, campo_label, campo_placeholder, disponivel)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            SEED_TIPOS_CONSULTA,
        )
    return True


def _ensure_seed_row(conn: psycopg.Connection, tipo_id: str) -> bool:
    """Devolve True quando o card foi criado agora."""
    existe = conn.execute("SELECT 1 FROM tipos_consulta WHERE id = %s", (tipo_id,)).fetchone()
    if existe:
        return False
    row = next((t for t in SEED_TIPOS_CONSULTA if t[0] == tipo_id), None)
    if row:
        conn.execute(
            """
            INSERT INTO tipos_consulta
                (id, nome, descricao, icone, custo_creditos, campo_label, campo_placeholder, disponivel)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            row,
        )
    return row is not None


def _ensure_tipo_ativo(conn: psycopg.Connection, tipo_id: str) -> None:
    conn.execute("UPDATE tipos_consulta SET disponivel = 1 WHERE id = %s", (tipo_id,))


def _ensure_tipo_manual(conn: psycopg.Connection, tipo_id: str) -> None:
    conn.execute(
        "UPDATE tipos_consulta SET disponivel = 1, manual = 1 WHERE id = %s", (tipo_id,)
    )


def _ensure_debitos_v4_migrado(conn: psycopg.Connection) -> None:
    tem_novo = conn.execute("SELECT 1 FROM tipos_consulta WHERE id = 'debitos-v4'").fetchone()
    if tem_novo:
        return
    tem_antigo = conn.execute("SELECT 1 FROM tipos_consulta WHERE id = 'debitos-multas'").fetchone()
    if tem_antigo:
        conn.execute(
            "UPDATE tipos_consulta SET id = 'debitos-v4', disponivel = 1 WHERE id = 'debitos-multas'"
        )
    else:
        _ensure_seed_row(conn, "debitos-v4")


# Consultas combinadas somam um produto por bloco; a completa tem preço único.
CUSTOS_APIPLACAS_CENTAVOS = {
    "apiplacas-basico": 3,
    "apiplacas-fipe": 5,
    "apiplacas-basico-fipe": 8,
    "apiplacas-chassi": 12,
    "apiplacas-renavam": 12,
    "apiplacas-motor": 12,
    "apiplacas-motor-chassi": 24,
    "apiplacas-completa": 20,
}


CAMPOS_INCLUIDOS = {
    "base-nacional-v2": "Dados do veículo\nMarca, modelo, ano, cor, chassi, motor, renavam\nRestrições (roubo/furto, judicial, tributária)\nSituação e município",
    "nacional": "Dados do veículo e proprietário\nRestrições gerais e RENAJUD\nComunicação de venda\nGravame comercial (financiadora, contrato, tipo de transação)",
    "estadual": "Dados do veículo (base estadual)\nProprietário\nRestrições (DPVAT, geral, roubo/furto, RENAJUD)",
    "gravame": "Financiadora e nº do contrato\nStatus de alienação fiduciária\nNome do financiado\nHistórico de movimentações do gravame",
    "analitico-veicular": "Relatório em PDF pronto\nFIPE\nProprietário atual\nHistórico de KM\nRENAJUD e RENAINF\nRoubo/furto\nRecall",
    "relatorio-veicular": "Relatório em PDF com identidade visual personalizável\nDados do veículo\nFIPE\nProprietário atual",
    "veicular-agrupados": "Dados do veículo (agregados própria)\nTabela FIPE com histórico de preços\nProprietário atual",
    "agregados-propria": "Placa, chassi, marca/modelo, versão\nAno fabricação/modelo\nCor, combustível, motor\nUF e cidade de emplacamento",
    "csv-completa": "Identificação do veículo (placa, chassi, Renavam, ano, cor, município e UF)\nProprietário atual\nRestrições de roubo e furto\nLaudo CSV (quando disponível)\nMultas Renainf\nBloqueios judiciais Renajud\nRecall\nComunicação de venda\nPDF do relatório",
    "apiplacas-completa": "Dados básicos do veículo (marca/modelo, cor, ano, município, UF, origem, espécie, tipo, combustível)\nMotor e chassi\nRenavam",
    "apiplacas-basico-fipe": "Dados básicos do veículo (marca/modelo, cor, ano, município, UF)\nValor de referência FIPE",
    "apiplacas-fipe": "Valor de referência FIPE\nMarca, modelo, ano e código FIPE\nHistórico de valores por mês",
    "apiplacas-basico": "Dados básicos do veículo (marca/modelo, cor, ano, município, UF)",
    "apiplacas-chassi": "Número do chassi",
    "apiplacas-renavam": "Número do Renavam",
    "apiplacas-motor": "Número do motor",
    "apiplacas-motor-chassi": "Número do motor\nNúmero do chassi",
    "leilao": "Análise de risco do veículo\nDados básicos do veículo\nHistórico de registros de leilão (comitente, data, condição)",
    "orcamento-veicular": "Dados do veículo e proprietário\nNada consta e apreensão (DETRAN)\nIPVA (SEFAZ)\nMultas (DETRAN e Bradesco)\nTaxas GRT\nTotal obrigatório",
    "debitos-v4": "IPVA em aberto\nLicenciamento em aberto\nMultas detalhadas (data, local, valor, artigo, pontos)\nOutros débitos e restrições",
    "score-veicular": "Pontuação de risco do veículo\nParecer elaborado por um operador\nDocumento anexo (quando aplicável)",
    "codigo-seguranca-atpve": "Código de segurança do ATPV-e\nInformado por um operador a partir do documento\nObservação do operador",
    "codigo-seguranca-crlv": "Código de segurança do CRLV\nInformado por um operador a partir do documento\nObservação do operador",
}


def _ensure_campos_incluidos(conn: psycopg.Connection) -> None:
    for tipo_id, campos in CAMPOS_INCLUIDOS.items():
        atual = conn.execute(
            "SELECT campos_incluidos FROM tipos_consulta WHERE id = %s", (tipo_id,)
        ).fetchone()
        if atual is not None and not atual["campos_incluidos"]:
            conn.execute(
                "UPDATE tipos_consulta SET campos_incluidos = %s WHERE id = %s",
                (campos, tipo_id),
            )


def _ensure_tipos_uniao21(conn: psycopg.Connection) -> None:
    """Cards das emissões automáticas. Nascem desativados: o admin confere o preço e ativa."""
    from app.uniao21_emissao import SERVICOS

    for tipo_id, s in SERVICOS.items():
        chassi = s.parametro == "chassi"
        conn.execute(
            """
            INSERT INTO tipos_consulta
                (id, nome, descricao, icone, custo_creditos, campo_label, campo_placeholder, disponivel,
                 campos_incluidos, custo_apibrasil_centavos)
            VALUES (%s, %s, %s, '📄', %s, %s, %s, 0, 'Documento oficial em PDF\nEmissão automática', %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (tipo_id, s.nome, s.descricao, s.preco_creditos, "Chassi" if chassi else "Placa",
             "17 caracteres" if chassi else "Ex: ABC1D23", s.custo_centavos),
        )


def _ensure_admin_exists(conn: psycopg.Connection) -> None:
    has_admin = conn.execute("SELECT COUNT(*) AS n FROM users WHERE is_admin = 1").fetchone()["n"]
    if has_admin:
        return
    primeiro = conn.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
    if primeiro:
        conn.execute(
            "UPDATE users SET is_admin = 1, status = 'aprovado' WHERE id = %s", (primeiro["id"],)
        )


def _ensure_configuracoes(conn: psycopg.Connection) -> None:
    existe = conn.execute("SELECT 1 FROM configuracoes_sistema WHERE id = 1").fetchone()
    if not existe:
        conn.execute(
            "INSERT INTO configuracoes_sistema (id, nome_sistema) VALUES (1, 'DataPainel')"
        )


def init_db() -> None:
    with db_session() as conn:
        for statement in SCHEMA_STATEMENTS:
            conn.execute(statement)
        _ensure_column(conn, "consultas", "tipo", "tipo TEXT NOT NULL DEFAULT 'base-nacional-v2'")
        _ensure_column(conn, "consultas", "resultado_json", "resultado_json TEXT")
        _ensure_column(conn, "consultas", "operador_id", "operador_id INTEGER")
        _ensure_column(conn, "consultas", "atendido_em", "atendido_em TIMESTAMP(0)")
        _ensure_column(conn, "consultas", "concluido_em", "concluido_em TIMESTAMP(0)")
        _ensure_column(conn, "consultas", "anexo_blob", "anexo_blob BYTEA")
        _ensure_column(conn, "consultas", "anexo_nome", "anexo_nome TEXT")
        _ensure_column(conn, "consultas", "anexo_tipo", "anexo_tipo TEXT")
        _ensure_column(conn, "consultas", "anexo_tamanho_original", "anexo_tamanho_original INTEGER")
        _ensure_column(conn, "consultas", "custo_apibrasil_centavos", "custo_apibrasil_centavos INTEGER")
        _ensure_column(conn, "consultas", "fornecedor_id", "fornecedor_id TEXT")
        _ensure_column(conn, "consultas", "api_chave_id", "api_chave_id INTEGER REFERENCES api_chaves (id)")
        _ensure_column(conn, "users", "is_admin", "is_admin INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "users", "is_operador", "is_operador INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "users", "status", "status TEXT NOT NULL DEFAULT 'aprovado'")
        _ensure_column(conn, "users", "tipo_profissional", "tipo_profissional TEXT")
        _ensure_column(conn, "users", "cnpj_ou_carteirinha", "cnpj_ou_carteirinha TEXT")
        _ensure_column(conn, "users", "documento_blob", "documento_blob BYTEA")
        _ensure_column(conn, "users", "documento_nome", "documento_nome TEXT")
        _ensure_column(conn, "users", "documento_tipo", "documento_tipo TEXT")
        _ensure_column(conn, "users", "aceite_termos_em", "aceite_termos_em TEXT")
        _ensure_column(conn, "users", "motivo_rejeicao", "motivo_rejeicao TEXT")
        _ensure_column(conn, "tipos_consulta", "campos_incluidos", "campos_incluidos TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tipos_consulta", "manual", "manual INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "tipos_consulta", "documentos_exigidos", "documentos_exigidos TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tipos_consulta", "segmentos_visiveis", "segmentos_visiveis TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "configuracoes_sistema", "saldo_apibrasil_centavos", "saldo_apibrasil_centavos INTEGER")
        _ensure_column(conn, "configuracoes_sistema", "saldo_apibrasil_atualizado_em", "saldo_apibrasil_atualizado_em TIMESTAMP(0)")
        _ensure_column(conn, "configuracoes_sistema", "saldo_minimo_apibrasil_centavos", "saldo_minimo_apibrasil_centavos INTEGER NOT NULL DEFAULT 5000")
        _ensure_column(conn, "tipos_consulta", "custo_apibrasil_centavos", "custo_apibrasil_centavos INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "configuracoes_sistema", "saldo_uniao21_centavos", "saldo_uniao21_centavos INTEGER")
        _ensure_column(conn, "configuracoes_sistema", "saldo_uniao21_atualizado_em", "saldo_uniao21_atualizado_em TIMESTAMP(0)")
        _ensure_column(conn, "configuracoes_sistema", "saldo_minimo_uniao21_centavos", "saldo_minimo_uniao21_centavos INTEGER NOT NULL DEFAULT 5000")
        _ensure_column(conn, "orcamentos", "custo_creditos", "custo_creditos INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "orcamentos", "custo_fornecedor_centavos", "custo_fornecedor_centavos INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "tipos_consulta", "arquivado", "arquivado INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "tipos_consulta", "fornecedor_id", "fornecedor_id INTEGER REFERENCES fornecedores (id)")
        _ensure_column(conn, "tipos_consulta", "api_metodo", "api_metodo TEXT NOT NULL DEFAULT 'POST'")
        _ensure_column(conn, "tipos_consulta", "api_caminho", "api_caminho TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tipos_consulta", "api_codigo", "api_codigo TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tipos_consulta", "api_corpo", "api_corpo TEXT NOT NULL DEFAULT ''")
        # Ativar e marcar como manual vale só na criação do card. Repetir a cada reinício desfazia
        # o que o admin tinha desativado no painel.
        instalacao_nova = _seed_tipos_consulta(conn)
        _ensure_configuracoes(conn)
        _ensure_seed_row(conn, "nacional")
        _ensure_seed_row(conn, "estadual")
        _ensure_seed_row(conn, "gravame")
        _ensure_seed_row(conn, "analitico-veicular")
        _ensure_seed_row(conn, "veicular-agrupados")
        _ensure_seed_row(conn, "relatorio-veicular")
        if instalacao_nova:
            _ensure_tipo_ativo(conn, "leilao")
        _ensure_seed_row(conn, "csv-completa")
        _ensure_seed_row(conn, "apiplacas-completa")
        _ensure_seed_row(conn, "apiplacas-basico-fipe")
        _ensure_seed_row(conn, "apiplacas-fipe")
        _ensure_seed_row(conn, "apiplacas-basico")
        _ensure_seed_row(conn, "apiplacas-chassi")
        _ensure_seed_row(conn, "apiplacas-renavam")
        _ensure_seed_row(conn, "apiplacas-motor")
        _ensure_seed_row(conn, "apiplacas-motor-chassi")
        _ensure_seed_row(conn, "orcamento-veicular")
        # Custo pago à APIBrasil por consulta (R$ 4,00). Só preenche se ainda estiver zerado,
        # para não sobrescrever um valor alterado pelo admin.
        conn.execute(
            "UPDATE tipos_consulta SET custo_apibrasil_centavos = 400 WHERE id = 'csv-completa' AND custo_apibrasil_centavos = 0"
        )
        # Nome que diz o que a consulta traz. Só troca o nome padrão antigo, não um definido pelo admin.
        conn.execute(
            "UPDATE tipos_consulta SET nome = 'Multas RENAINF e Comunicação de Venda' "
            "WHERE id = 'csv-completa' AND nome = 'CSV Completa'"
        )
        # Custo pago à API Placas por consulta, em centavos (página de valores, dez/2026).
        # Também só preenche se ainda estiver zerado.
        for tipo_id, centavos in CUSTOS_APIPLACAS_CENTAVOS.items():
            conn.execute(
                "UPDATE tipos_consulta SET custo_apibrasil_centavos = %s WHERE id = %s AND custo_apibrasil_centavos = 0",
                (centavos, tipo_id),
            )
        _ensure_debitos_v4_migrado(conn)
        if instalacao_nova:
            _ensure_tipo_manual(conn, "score-veicular")
        for tipo_id in ("codigo-seguranca-atpve", "codigo-seguranca-crlv"):
            if _ensure_seed_row(conn, tipo_id) or instalacao_nova:
                _ensure_tipo_manual(conn, tipo_id)
        _ensure_campos_incluidos(conn)
        _ensure_tipos_uniao21(conn)
        _ensure_admin_exists(conn)
