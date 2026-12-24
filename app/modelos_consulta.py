"""Modelos de consulta: um exemplo de resultado por tipo, para o cliente ver o que vai receber.

TODOS OS DADOS SÃO FICTÍCIOS. O repositório é público: nunca cole aqui uma resposta real de
veículo ou pessoa.

Cada modelo tem o mesmo formato da resposta do fornecedor (exemplos em doc.apibrasil.io) e passa
pelo mesmo formatador do resultado real. Para um novo tipo de consulta, basta acrescentar uma
entrada em MODELOS com o id do tipo; o botão "Ver modelo" aparece sozinho no card.
"""

from dataclasses import dataclass

PLACA = "ABC1D23"
CHASSI = "9BWZZZ000XX000000"
RENAVAM = "00000000000"
PROPRIETARIO = "CLIENTE EXEMPLO DA SILVA"
# Já mascarado: nem no exemplo aparece um número de documento.
DOCUMENTO = "***.***.***-00"
FINANCEIRA = "BANCO EXEMPLO S.A."


@dataclass(frozen=True)
class ModeloConsulta:
    resultado: dict
    observacao: str = ""


_VEICULO = {
    "placa": PLACA,
    "chassi": CHASSI,
    "renavam": RENAVAM,
    "marca_modelo": "MARCA EXEMPLO/MODELO 1.0",
    "ano_fabricacao": "2020",
    "ano_modelo": "2021",
    "cor_veiculo": "PRATA",
    "combustivel": "ALCOOL/GASOLINA",
    "municipio": "CIDADE EXEMPLO",
    "uf": "RJ",
}

_DONO = {"nome": PROPRIETARIO, "documento": DOCUMENTO}

_DONO_ATUAL = {**_VEICULO, "proprietario_nome": PROPRIETARIO, "proprietario_documento": DOCUMENTO}

_FIPE = [
    {
        "marca": "Marca Exemplo",
        "modelo": "Modelo 1.0",
        "ano_modelo": "2021",
        "codigo_fipe": "000000-0",
        "mes_referencia": "mês de exemplo",
        "valor": 55000,
    }
]

_GRAVAME = {
    "status_do_veiculo": "ALIENACAO FIDUCIARIA",
    "financeira": FINANCEIRA,
    "numero_contrato": "000000000",
    "data_gravame": "10/03/2021",
    "nome_financiado": PROPRIETARIO,
}

_AGREGADOS = {
    "placa": PLACA,
    "chassi": CHASSI,
    "marca": "MARCA EXEMPLO",
    "modelo": "MODELO 1.0",
    "versao": "1.0 FLEX",
    "ano_fabricacao": 2020,
    "ano_modelo": 2021,
    "cor": "PRATA",
    "combustivel": "ALCOOL/GASOLINA",
    "numero_motor": "EXEMPLO000000",
    "potencia": 80,
    "cilindradas": 999,
    "quantidade_lugares": 5,
    "especie": "PASSAGEIRO",
    "uf_jurisdicao": "RJ",
    "cidade": "CIDADE EXEMPLO",
}


def _restricoes(renajud: str = "0") -> dict:
    return {
        "existe_restricao_geral": "0",
        "existe_restricao_renajud": renajud,
        "existe_restricao_roubo_furto": "0",
        "veiculo_baixado": "0",
    }


def _codigo_seguranca(documento: str) -> ModeloConsulta:
    return ModeloConsulta(
        resultado={
            "data": {
                "placa": PLACA,
                "codigo_de_seguranca": "00000000000",
                "observacao": f"Código lido no {documento} por um operador.",
            }
        },
        observacao="Consulta atendida por um operador: o resultado não sai na hora.",
    )


MODELOS: dict[str, ModeloConsulta] = {
    "csv-completa": ModeloConsulta(
        resultado={
            "data": {
                "veicular": {
                    "bin_nacional": {
                        **_VEICULO,
                        "situacao": "EM CIRCULACAO",
                        "proprietario": _DONO,
                        "restricoes": _restricoes(renajud="1"),
                    },
                    "comunicado_venda": {"quantidade_ocorrencias": "1"},
                    "csv": {"quantidade_ocorrencia": "0"},
                    "recall": {"quantidade_ocorrencias": "0"},
                    "renainf": {
                        "qtd_ocorrencias": "1",
                        "ocorrencias": [
                            {
                                "auto_infracao": "EXEMPLO0001",
                                "data_infracao": "15/02/2025 10:30",
                                "infracao": "ESTACIONAR EM LOCAL PROIBIDO",
                                "orgao_autuador": "ORGAO EXEMPLO",
                                "valor_infracao": "195,23",
                            }
                        ],
                    },
                    "renajud": {
                        "quantidade_ocorrencias": "1",
                        "ocorrencias": [
                            {
                                "data": "2025-01-20",
                                "tribunal": "TRIBUNAL EXEMPLO",
                                "orgao_judiciario": "VARA CIVEL EXEMPLO",
                                "processo": "00000000000000000000",
                                "restricoes": "TRANSFERENCIA",
                            }
                        ],
                    },
                }
            }
        },
        observacao=(
            "Se houver comunicação de venda, os dados informados pela base aparecem junto da "
            "quantidade de ocorrências. O relatório também pode trazer o PDF."
        ),
    ),
    "debitos-v4": ModeloConsulta(
        resultado={
            "data": {
                "dadosDoVeiculo": {"placa": PLACA, "chassi": CHASSI, "renavam": RENAVAM, "totalDebito": 1089.45},
                "debitosIPVA": {"totalDebito": 720.00},
                "debitosLicenciamento": {"totalDebito": 174.22},
                "debitosDPVAT": {"totalDebito": 0.0},
                "debitosMultas": {
                    "quantidade": 1,
                    "totalDebito": 195.23,
                    "ocorrencia": [
                        {
                            "dataHoraMulta": "2025-02-15 10:30",
                            "dataVencimento": "2025-04-18",
                            "descricao": "Estacionar em local proibido",
                            "local": "Rua Exemplo, 100",
                            "uf": "RJ",
                            "valor": 195.23,
                        }
                    ],
                },
                "outrosDebitos": {"totalDebito": 0.0},
            }
        }
    ),
    "base-nacional-v2": ModeloConsulta(
        resultado={
            "data": {
                "placa": PLACA,
                "chassi": CHASSI,
                "marcaModelo": "MARCA EXEMPLO/MODELO 1.0",
                "anoModelo": "2021",
                "corVeiculo": "PRATA",
                "combustivel": "ALCOOL/GASOLINA",
                "numMotor": "EXEMPLO000000",
                "municipio": "CIDADE EXEMPLO",
                "uf": "RJ",
                "situacaoVeiculo": "EM CIRCULACAO",
                "situacaoChassi": "REGULAR",
                "baseNacional": {
                    "renavam": RENAVAM,
                    "indicadorRestricaoRenajud": "NAO",
                    "dtEmissaoCrv": "11/05/2024",
                    "restricaoFinanciadora": FINANCEIRA,
                },
            }
        }
    ),
    "nacional": ModeloConsulta(
        resultado={
            "data": {
                **_VEICULO,
                "situacao": "EM CIRCULACAO",
                "data_emissao_ultimo_crv": "06/12/2023",
                "proprietario": _DONO,
                "restricoes": _restricoes(),
            }
        }
    ),
    "estadual": ModeloConsulta(
        resultado={
            "data": {
                "bin_estadual": {
                    **_VEICULO,
                    "situacao": "EM CIRCULACAO",
                    "proprietario": _DONO,
                    "restricoes": {
                        **_restricoes(),
                        "dpvat": {"existe_pendencia": "0", "valor_pendencia": "0,00"},
                        "ipva": {"existe_pendencia": "1", "valor_pendencia": "720,00"},
                        "licenciamento": {"existe_pendencia": "0", "valor_pendencia": "0,00"},
                        "multas": {"existe_pendencia": "1", "valor_pendencia": "195,23"},
                    },
                }
            }
        }
    ),
    "gravame": ModeloConsulta(
        resultado={
            "data": {
                "placa": PLACA,
                "chassi": CHASSI,
                **_GRAVAME,
                "historico": [
                    {
                        "banco": FINANCEIRA,
                        "data_contrato": "2021-03-10",
                        "uf": "RJ",
                        "situacao": "VEICULO COM ALIENACAO",
                    }
                ],
            }
        }
    ),
    "analitico-veicular": ModeloConsulta(
        resultado={"data": {"veiculo": {**_DONO_ATUAL, "motor": "EXEMPLO000000"}}},
        observacao=(
            "O resultado traz estes dados na tela e um relatório em PDF, onde ficam FIPE, histórico "
            "de KM, RENAJUD, RENAINF, roubo/furto e recall."
        ),
    ),
    "relatorio-veicular": ModeloConsulta(
        resultado={
            "data": {
                "placa": PLACA,
                "chassi": CHASSI,
                "fabricante": "MARCA EXEMPLO",
                "modelo": "MODELO 1.0",
                "ano_fabricacao": 2020,
                "ano_modelo": 2021,
                "cor": "PRATA",
                "combustivel": "ALCOOL / GASOLINA",
                "potencia": 80,
                "quantidade_lugares": 5,
                "uf_jurisdicao": "RJ",
            }
        },
        observacao="O resultado também traz um relatório em PDF.",
    ),
    "veicular-agrupados": ModeloConsulta(
        resultado={
            "data": {
                "agregados-propria": _AGREGADOS,
                "fipe": {"valores": _FIPE},
                "proprietario-atual": _DONO_ATUAL,
            }
        }
    ),
    "agregados-propria": ModeloConsulta(resultado={"data": _AGREGADOS}),
    "leilao": ModeloConsulta(
        resultado={
            "data": {
                "analise_risco": {"indice_risco": "3", "parecer": "Exemplo de parecer sobre o risco do veículo."},
                "dados_veiculo": {
                    "placa": PLACA,
                    "chassi": CHASSI,
                    "marca_modelo": "MARCA EXEMPLO/MODELO 1.0",
                    "cor": "PRATA",
                },
                "leilao": {
                    "quantidade_leilao": "1",
                    "registro": [
                        {
                            "data_leilao": "20/01/2023",
                            "comitente": "SEGURADORA EXEMPLO",
                            "leiloeiro": "LEILOEIRO EXEMPLO",
                            "lote": "0000",
                            "condicao_geral_do_veiculo": "SINISTRADO",
                        }
                    ],
                },
            }
        }
    ),
    "codigo-seguranca-atpve": _codigo_seguranca("ATPV-e"),
    "codigo-seguranca-crlv": _codigo_seguranca("CRLV"),
}
