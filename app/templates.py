from fastapi.templating import Jinja2Templates

from app.chat import contar_conversas_nao_lidas, contar_nao_lidas_cliente
from app.config_sistema import get_configuracoes
from app.credits import contar_pendentes_manuais
from app.documentos import ACCEPT_DOCUMENTOS
from app.saldo_apibrasil import mensagem_alerta_saldo
from app.saldo_uniao21 import mensagem_alerta_saldo as mensagem_alerta_saldo_uniao21

templates = Jinja2Templates(directory="templates")
templates.env.globals["get_config"] = get_configuracoes
templates.env.globals["accept_documentos"] = ACCEPT_DOCUMENTOS


def get_chat_nao_lidas(user: dict) -> int:
    if user["is_operador"] or user["is_admin"]:
        return contar_conversas_nao_lidas()
    return contar_nao_lidas_cliente(user["id"])


templates.env.globals["get_chat_nao_lidas"] = get_chat_nao_lidas


def get_fila_pendentes(user: dict) -> int:
    if user["is_operador"] or user["is_admin"]:
        return contar_pendentes_manuais()
    return 0


templates.env.globals["get_fila_pendentes"] = get_fila_pendentes


def alerta_saldo_apibrasil(user: dict | None) -> str | None:
    """Aviso de saldo baixo na APIBrasil, mostrado só para administradores."""
    if not user or not user["is_admin"]:
        return None
    return mensagem_alerta_saldo()


templates.env.globals["alerta_saldo_apibrasil"] = alerta_saldo_apibrasil


def alerta_saldo_uniao21(user: dict | None) -> str | None:
    """Aviso de saldo baixo na União 21, mostrado só para administradores."""
    if not user or not user["is_admin"]:
        return None
    return mensagem_alerta_saldo_uniao21()


templates.env.globals["alerta_saldo_uniao21"] = alerta_saldo_uniao21
