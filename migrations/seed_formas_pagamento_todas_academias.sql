-- =========================================================================
-- Cria as formas padrão (Dinheiro, PIX, Boleto) em TODAS as academias.
-- Use quando formas_pagamento existir mas estiver vazia (0 registros).
-- Executar: mysql -u USUARIO -p unimaster < seed_formas_pagamento_todas_academias.sql
-- Pode executar várias vezes: INSERT IGNORE respeita UNIQUE (id_academia, nome).
-- =========================================================================

INSERT IGNORE INTO formas_pagamento (id_academia, nome, ordem, ativo)
SELECT a.id, x.nome, x.ordem, 1
FROM academias a
CROSS JOIN (
  SELECT 'Dinheiro' AS nome, 1 AS ordem
  UNION ALL SELECT 'PIX', 2
  UNION ALL SELECT 'Boleto', 3
) AS x;
