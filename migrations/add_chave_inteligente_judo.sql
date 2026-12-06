-- Chave progressiva: melhor de 3, round-robin, eliminatória + repescagem (feeds)
USE unimaster;

CREATE TABLE IF NOT EXISTS judo_bo3_series (
  id INT AUTO_INCREMENT PRIMARY KEY,
  evento_id INT NOT NULL,
  categoria_id INT NULL,
  categoria_nome VARCHAR(255) NULL,
  atleta_a_nome VARCHAR(255) NOT NULL,
  atleta_a_academia VARCHAR(255) NULL,
  atleta_b_nome VARCHAR(255) NOT NULL,
  atleta_b_academia VARCHAR(255) NULL,
  vitorias_a TINYINT UNSIGNED NOT NULL DEFAULT 0,
  vitorias_b TINYINT UNSIGNED NOT NULL DEFAULT 0,
  concluido TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_bo3_ev (evento_id),
  CONSTRAINT fk_bo3_ev FOREIGN KEY (evento_id) REFERENCES eventos_competicoes(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Quem alimenta qual slot (vencedor ou perdedor de uma luta)
CREATE TABLE IF NOT EXISTS judo_chave_feed (
  id INT AUTO_INCREMENT PRIMARY KEY,
  destino_luta_id INT NOT NULL,
  destino_lado ENUM('branco', 'azul') NOT NULL,
  tipo ENUM('vencedor', 'perdedor') NOT NULL,
  origem_luta_id INT NOT NULL,
  INDEX idx_dest (destino_luta_id),
  INDEX idx_orig (origem_luta_id),
  CONSTRAINT fk_feed_dest FOREIGN KEY (destino_luta_id) REFERENCES judo_lutas(id) ON DELETE CASCADE,
  CONSTRAINT fk_feed_orig FOREIGN KEY (origem_luta_id) REFERENCES judo_lutas(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE judo_lutas
  ADD COLUMN chave_sistema VARCHAR(32) NULL COMMENT 'bo3, round_robin, elim_rep',
  ADD COLUMN bo3_serie_id INT NULL,
  ADD COLUMN chave_fase VARCHAR(48) NULL COMMENT 'principal, repescagem, terceiro, melhor_de_3';

ALTER TABLE judo_lutas
  ADD CONSTRAINT fk_judo_bo3_serie FOREIGN KEY (bo3_serie_id) REFERENCES judo_bo3_series(id) ON DELETE SET NULL;
