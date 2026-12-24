-- Ajuste de preços (venda arredondada para cima, em créditos inteiros, mínimo R$ 1).
-- custo_creditos = preço de venda (1 crédito = R$ 1)
-- custo_apibrasil_centavos = custo real do serviço na APIBrasil (em centavos)
--
-- Rode uma vez no PostgreSQL do EasyPanel (console do serviço de banco).

BEGIN;

UPDATE tipos_consulta SET custo_creditos = 13, custo_apibrasil_centavos = 320  WHERE id = 'base-nacional-v2';
UPDATE tipos_consulta SET custo_creditos = 11, custo_apibrasil_centavos = 271  WHERE id = 'gravame';
UPDATE tipos_consulta SET custo_creditos = 49, custo_apibrasil_centavos = 1223 WHERE id = 'analitico-veicular';
UPDATE tipos_consulta SET custo_creditos = 4,  custo_apibrasil_centavos = 90   WHERE id = 'relatorio-veicular';
UPDATE tipos_consulta SET custo_creditos = 16, custo_apibrasil_centavos = 400  WHERE id = 'csv-completa';
UPDATE tipos_consulta SET custo_creditos = 10, custo_apibrasil_centavos = 250  WHERE id = 'estadual';

-- Confere o resultado antes de confirmar
SELECT id, nome, custo_creditos AS venda_creditos, custo_apibrasil_centavos AS custo_centavos
FROM tipos_consulta
WHERE id IN ('base-nacional-v2', 'gravame', 'analitico-veicular', 'relatorio-veicular', 'csv-completa', 'estadual')
ORDER BY id;

COMMIT;
