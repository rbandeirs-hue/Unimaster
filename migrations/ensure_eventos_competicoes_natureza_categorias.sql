-- Garante colunas natureza e categorias_modo (calendário / placar por aproximação).
-- Idempotente: ignore erro se a coluna já existir.
-- Execute: USE unimaster; source ...

ALTER TABLE eventos_competicoes
  ADD COLUMN natureza ENUM('oficial', 'festival') NULL DEFAULT NULL
    COMMENT 'Competição: oficial (calendário competição) ou festival (calendário evento)'
    AFTER tipo;

ALTER TABLE eventos_competicoes
  ADD COLUMN categorias_modo ENUM('padrao', 'aproximacao') NOT NULL DEFAULT 'padrao'
    COMMENT 'Competição: categorias globais ou lista por aproximação'
    AFTER natureza;

UPDATE eventos_competicoes SET natureza = 'oficial' WHERE tipo = 'competicao' AND natureza IS NULL;
UPDATE eventos_competicoes SET natureza = NULL WHERE tipo = 'evento';

CREATE TABLE IF NOT EXISTS eventos_competicoes_categorias_aprox (
  id INT AUTO_INCREMENT PRIMARY KEY,
  evento_id INT NOT NULL,
  nome VARCHAR(200) NOT NULL,
  ordem INT NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_ev_cat_aprox (evento_id),
  CONSTRAINT fk_cat_aprox_evento FOREIGN KEY (evento_id) REFERENCES eventos_competicoes(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
