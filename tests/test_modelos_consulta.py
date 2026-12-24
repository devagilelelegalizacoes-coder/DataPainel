"""Modelos de consulta: exemplos fictícios, sem cobrança e sem dados pessoais."""

import os
import re

import pytest

os.environ.setdefault("SESSION_SECRET_KEY", "chave-so-de-teste")

from app.consulta_formatter import montar_view  # noqa: E402
from app.consulta_types import ConsultaType  # noqa: E402
from app.modelos_consulta import MODELOS, PLACA  # noqa: E402
from app.templates import templates  # noqa: E402


@pytest.mark.parametrize("tipo_id", MODELOS)
def test_modelo_gera_resultado_sem_documento_completo(tipo_id):
    view = montar_view(MODELOS[tipo_id].resultado)
    assert view.campos_principais or view.secoes

    texto = str(view.campos_principais) + str(view.secoes)
    assert PLACA in texto
    # Nenhum CPF, formatado ou não (sequências só de zeros são os identificadores de exemplo).
    assert not re.search(r"\d{3}\.\d{3}\.\d{3}-\d{2}", texto)
    assert all(set(n) == {"0"} for n in re.findall(r"(?<!\d)\d{11}(?!\d)", texto))


def test_csv_completa_mostra_renainf_e_comunicacao_de_venda():
    view = montar_view(MODELOS["csv-completa"].resultado)
    titulos = " | ".join(secao.titulo for secao in view.secoes)
    assert "Renainf" in titulos
    assert "Comunicado Venda" in titulos


def test_resultado_real_e_modelo_usam_o_mesmo_bloco():
    for nome in ("consulta_detalhe.html", "consulta_modelo.html"):
        fonte = templates.env.loader.get_source(templates.env, nome)[0]
        assert '{% include "_resultado.html" %}' in fonte


def _tipo(segmentos=""):
    return ConsultaType("csv-completa", "CSV Completa", "d", "🛡️", 16, "Placa", "x", segmentos_visiveis=segmentos)


def test_rota_do_modelo_nao_cobra_e_respeita_segmento(monkeypatch):
    from fastapi import HTTPException

    from app.routers import consultas

    def proibido(*args, **kwargs):
        raise AssertionError("o modelo não pode cobrar nem consultar")

    usuario = {"id": 1, "tipo_profissional": "despachante"}
    monkeypatch.setattr(consultas, "get_current_user", lambda request: usuario)
    monkeypatch.setattr(consultas, "resolver_custo", lambda user, tipo: tipo.custo_creditos)
    monkeypatch.setattr(consultas, "debitar_creditos", proibido)
    monkeypatch.setattr(consultas, "_executar_consulta", proibido)
    monkeypatch.setattr(consultas, "registrar_consulta", proibido)
    monkeypatch.setattr(consultas.templates, "TemplateResponse", lambda request, nome, contexto: (nome, contexto))

    monkeypatch.setattr(consultas, "get_consulta_type", lambda tipo_id: _tipo())
    nome, contexto = consultas.consulta_modelo(None, "csv-completa")
    assert nome == "consulta_modelo.html"
    assert contexto["secoes"]

    monkeypatch.setattr(consultas, "get_consulta_type", lambda tipo_id: _tipo("agencia"))
    with pytest.raises(HTTPException):
        consultas.consulta_modelo(None, "csv-completa")
