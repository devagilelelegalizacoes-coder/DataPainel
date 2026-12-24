"""Situação final do orçamento veicular, com respostas simuladas (sem API nem banco).

Rodar na raiz do projeto: python -m pytest
"""

from apibrasil.consulta_facil import ConsultaFacilError
from app.orcamento_regras import executar

PLACA = "ABC1D23"
CHASSI = "9BWZZZ377VT004251"
DOCUMENTO = "12345678901"
SEM_DEBITOS = {
    "MULTAS": "NÃO",
    "IPVA": "NÃO",
    "DIVIDA_ATIVA": "NÃO",
    "TAXA_DE_LICENCIAMENTO_ANUAL": "NÃO",
    "TAXA_DE_EMISSAO_DE_CRLV": "NÃO",
    "LICENCIAMENTO_ATRASADO": "NÃO",
    "DPVAT": "NÃO",
}


class CacheVazio:
    def get(self, placa):
        return None

    def set(self, placa, renavam, chassi, dados):
        pass


class ApiSimulada:
    """Veículo sem débitos. `falha_nada_consta` simula o DETRAN fora do ar só nessa etapa."""

    def __init__(self, falha_nada_consta=False):
        self.falha_nada_consta = falha_nada_consta

    def completa(self, placa):
        return {
            "renavam": {"dados": {"renavam": "123456789"}},
            "chassi": {"dados": {"chassi": CHASSI}},
        }

    def descobrir_cpf(self, renavam):
        return {"cpf": DOCUMENTO, "nome": "FULANO"}

    def cadastro(self, placa):
        return {"nome": "FULANO", "has_gravame": False}

    def nada_consta(self, placa, chassi, renavam, doc_type, doc_num):
        if self.falha_nada_consta:
            raise ConsultaFacilError("Tempo esgotado na API de consultas", 408)
        return {"debitos": SEM_DEBITOS}

    def ipva(self, renavam):
        return {"total_a_pagar": "R$ 0,00", "debitos_ipva": []}

    def multas_detran(self, renavam, documento):
        return []

    def grm(self, renavam, documento):
        return {"detalhes": []}

    def grt(self, renavam, documento):
        return {"detalhes": []}


def rodar(api):
    return executar(PLACA, None, None, None, api, CacheVazio(), lambda etapas, dados: None)


def test_todas_as_fontes_respondem_fica_concluido():
    out = rodar(ApiSimulada())

    assert out["etapas"]["nada_consta"]["status"] == "ok"
    assert out["dados"]["resumo"]["situacao"] == "concluido"
    assert out["dados"]["resumo"]["pendencias"] == []


def test_falha_no_nada_consta_fica_parcial():
    out = rodar(ApiSimulada(falha_nada_consta=True))

    # As outras fontes respondem: a única pendência é o nada consta.
    assert [c for c, e in out["etapas"].items() if e["status"] == "falha"] == ["nada_consta"]
    assert out["dados"]["resumo"]["situacao"] == "parcial"
    assert out["dados"]["resumo"]["pendencias"] == ["Nada consta do DETRAN não consultado"]
    assert {i["valor"] for i in out["dados"]["nada_consta_itens"]} == {"não foi possível consultar"}
