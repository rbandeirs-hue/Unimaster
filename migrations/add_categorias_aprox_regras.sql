-- Regras automáticas: ano de nascimento, sexo, faixa de peso (kg).
-- NULL em um critério = não restringe por aquele critério.

ALTER TABLE eventos_competicoes_categorias_aprox
  ADD COLUMN ano_nasc_min SMALLINT NULL DEFAULT NULL COMMENT 'Ano nascimento mínimo (inclusive)',
  ADD COLUMN ano_nasc_max SMALLINT NULL DEFAULT NULL COMMENT 'Ano nascimento máximo (inclusive)',
  ADD COLUMN genero_aprox ENUM('A','M','F','O') NOT NULL DEFAULT 'A' COMMENT 'A=qualquer sexo',
  ADD COLUMN peso_min_kg DECIMAL(6,2) NULL DEFAULT NULL,
  ADD COLUMN peso_max_kg DECIMAL(6,2) NULL DEFAULT NULL;
