-- Vincular graduacao a modalidade (opcional)
USE unimaster;

ALTER TABLE graduacao
  ADD COLUMN IF NOT EXISTS modalidade_id INT(11) NULL DEFAULT NULL
    COMMENT 'NULL = graduacao generica; preenchido = graduacao especifica da modalidade'
    AFTER categoria;

-- Índice para filtros por modalidade
ALTER TABLE graduacao
  ADD INDEX IF NOT EXISTS idx_graduacao_modalidade_id (modalidade_id);

-- Classificar automaticamente graduacoes atuais como Judô.
-- Prioriza modalidade com nome "Judô/Judo"; se não existir, tenta id=1.
UPDATE graduacao g
JOIN (
  SELECT id
  FROM modalidade
  WHERE LOWER(REPLACE(nome, 'ô', 'o')) LIKE '%judo%'
  ORDER BY id
  LIMIT 1
) j ON 1=1
SET g.modalidade_id = j.id
WHERE g.modalidade_id IS NULL;

UPDATE graduacao
SET modalidade_id = 1
WHERE modalidade_id IS NULL
  AND EXISTS (SELECT 1 FROM modalidade WHERE id = 1);
