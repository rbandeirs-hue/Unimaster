-- Placar por área: quantidade de áreas na competição e alocação por luta.
-- Execute no banco: USE unimaster; depois rode este arquivo.

ALTER TABLE eventos_competicoes
  ADD COLUMN placar_num_areas INT NOT NULL DEFAULT 1 COMMENT 'Quantidade de áreas do placar';

ALTER TABLE judo_lutas
  ADD COLUMN area_num INT NOT NULL DEFAULT 1 COMMENT 'Número da área (1..placar_num_areas)';

CREATE INDEX idx_judo_lutas_evento_area ON judo_lutas (evento_id, area_num);
