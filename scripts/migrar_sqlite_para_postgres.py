"""Copia os dados de um banco SQLite (versão antiga do DataPainel) para o PostgreSQL.

Uso (a partir da raiz do projeto, com DATABASE_URL definido no ambiente ou no .env):

    python scripts/migrar_sqlite_para_postgres.py --sqlite data/app.db --confirmar

Comportamento:
- Cria o schema no PostgreSQL com app.database.init_db().
- Apaga o conteúdo das tabelas de destino (TRUNCATE) e copia tudo numa única transação.
  Se qualquer etapa falhar, nada é gravado.
- Preserva os ids originais, para que links, anexos e referências continuem válidos.
- Converte as colunas de data (TEXT no SQLite) para TIMESTAMP no PostgreSQL.
- Reajusta as sequências de id para o próximo valor livre.

Sem --confirmar o script só mostra o que faria (contagem por tabela) e não grava nada.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from app.database import get_pool, init_db  # noqa: E402

# Ordem respeita as chaves estrangeiras (pai antes de filho).
TABELAS = [
    "configuracoes_sistema",
    "users",
    "tipos_consulta",
    "precos_segmento",
    "precos_clientes",
    "consultas",
    "consulta_documentos",
    "mensagens_chat",
    "ajustes_creditos",
    "pagamentos",
]

COLUNAS_DATA = {"created_at", "atendido_em", "concluido_em"}


def _converter_data(valor):
    """Converte texto de data do SQLite ('YYYY-MM-DD HH:MM:SS') em datetime para o PostgreSQL."""
    if valor is None or isinstance(valor, datetime):
        return valor
    if isinstance(valor, str):
        return datetime.fromisoformat(valor.replace("Z", "+00:00"))
    return valor


def _colunas_sqlite(conn: sqlite3.Connection, tabela: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({tabela})")]


def _colunas_postgres(cur, tabela: str) -> list[str]:
    cur.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
        (tabela,),
    )
    return [row["column_name"] for row in cur.fetchall()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sqlite", default=str(ROOT / "data" / "app.db"), help="caminho do arquivo SQLite de origem")
    parser.add_argument("--confirmar", action="store_true", help="grava no PostgreSQL (sem esta flag, só simula)")
    args = parser.parse_args()

    origem = Path(args.sqlite)
    if not origem.exists():
        print(f"Arquivo SQLite não encontrado: {origem}")
        return 1

    src = sqlite3.connect(origem)
    src.row_factory = sqlite3.Row

    # Contagem de origem (sempre mostrada)
    contagens = {}
    for tabela in TABELAS:
        try:
            contagens[tabela] = src.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]
        except sqlite3.OperationalError:
            contagens[tabela] = None  # tabela ausente na origem
    print("Origem (SQLite):")
    for tabela, total in contagens.items():
        print(f"  {tabela:24} {'(ausente)' if total is None else total}")

    if not args.confirmar:
        print("\nSimulação: nada foi gravado. Rode novamente com --confirmar para copiar.")
        return 0

    init_db()  # garante o schema no PostgreSQL

    with get_pool().connection() as dst:
        with dst.cursor() as cur:
            cur.execute("TRUNCATE " + ", ".join(TABELAS) + " RESTART IDENTITY CASCADE")

            for tabela in TABELAS:
                if contagens[tabela] is None:
                    continue
                colunas_src = _colunas_sqlite(src, tabela)
                colunas_dst = set(_colunas_postgres(cur, tabela))
                colunas = [c for c in colunas_src if c in colunas_dst]
                if not colunas:
                    continue

                sql = (
                    f"INSERT INTO {tabela} ({', '.join(colunas)}) "
                    f"VALUES ({', '.join(['%s'] * len(colunas))})"
                )
                linhas = []
                for row in src.execute(f"SELECT {', '.join(colunas)} FROM {tabela}"):
                    linhas.append(
                        tuple(
                            _converter_data(row[c]) if c in COLUNAS_DATA else row[c]
                            for c in colunas
                        )
                    )
                if linhas:
                    cur.executemany(sql, linhas)

                # Reajusta a sequência de id (só tabelas com id SERIAL; tipos_consulta usa id TEXT)
                if "id" in colunas:
                    cur.execute("SELECT pg_get_serial_sequence(%s, 'id') AS seq", (tabela,))
                    if cur.fetchone()["seq"]:
                        cur.execute(
                            f"SELECT setval(pg_get_serial_sequence('{tabela}', 'id'), "
                            f"COALESCE((SELECT MAX(id) FROM {tabela}), 1), "
                            f"(SELECT MAX(id) IS NOT NULL FROM {tabela}))"
                        )
                print(f"  copiado: {tabela:24} {len(linhas)} linha(s)")

    print("\nMigração concluída (transação confirmada).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
