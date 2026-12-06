-- =====================================================================
-- Garante colunas id_forma_pagamento em mensalidade_aluno e receitas.
-- Execute no schema da aplicação (ex.: mysql -u USER -p unimaster < este_arquivo).
-- Pode executar várias vezes: só altera se a coluna ainda não existir.
-- =====================================================================

-- 1) mensalidade_aluno
SELECT COUNT(*) INTO @n
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mensalidade_aluno' AND COLUMN_NAME = 'id_forma_pagamento';

SET @q = IF(@n = 0,
  'ALTER TABLE mensalidade_aluno ADD COLUMN id_forma_pagamento INT(11) NULL DEFAULT NULL COMMENT ''Forma ao quitar'' AFTER valor_pago',
  'SELECT 1');
PREPARE p FROM @q;
EXECUTE p;
DEALLOCATE PREPARE p;

-- 2) receitas — depois de id_mensalidade_aluno se essa coluna existir; senão só ADD
SELECT COUNT(*) INTO @nrec
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'receitas' AND COLUMN_NAME = 'id_forma_pagamento';

SELECT COUNT(*) INTO @nrec_ma
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'receitas' AND COLUMN_NAME = 'id_mensalidade_aluno';

SET @q2 = IF(@nrec > 0, 'SELECT 1',
  IF(@nrec_ma > 0,
    'ALTER TABLE receitas ADD COLUMN id_forma_pagamento INT(11) NULL DEFAULT NULL COMMENT ''Forma de pagamento'' AFTER id_mensalidade_aluno',
    'ALTER TABLE receitas ADD COLUMN id_forma_pagamento INT(11) NULL DEFAULT NULL COMMENT ''Forma de pagamento'''));

PREPARE p2 FROM @q2;
EXECUTE p2;
DEALLOCATE PREPARE p2;
