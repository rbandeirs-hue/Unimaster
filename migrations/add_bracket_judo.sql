-- ============================================================
-- Chave eliminatória (bracket) no placar de judô
-- ============================================================
-- round: 1 = 1ª rodada, 2 = semifinal, 3 = final (4 = 3º lugar se quiser)
-- posicao_rodada: ordem da luta dentro da rodada
-- luta_origem_branco_id / luta_origem_azul_id: lutas cujos vencedores se enfrentam nesta (NULL na 1ª rodada)

USE unimaster;

ALTER TABLE judo_lutas
  ADD COLUMN round TINYINT UNSIGNED DEFAULT 1 COMMENT '1=1ª rodada, 2=semi, 3=final',
  ADD COLUMN posicao_rodada SMALLINT UNSIGNED DEFAULT 0 COMMENT 'Posição na rodada',
  ADD COLUMN luta_origem_branco_id INT NULL COMMENT 'Luta cujo vencedor é o atleta branco aqui',
  ADD COLUMN luta_origem_azul_id INT NULL COMMENT 'Luta cujo vencedor é o atleta azul aqui';

ALTER TABLE judo_lutas
  ADD CONSTRAINT fk_judo_luta_origem_branco FOREIGN KEY (luta_origem_branco_id) REFERENCES judo_lutas(id) ON DELETE SET NULL,
  ADD CONSTRAINT fk_judo_luta_origem_azul FOREIGN KEY (luta_origem_azul_id) REFERENCES judo_lutas(id) ON DELETE SET NULL;

CREATE INDEX idx_judo_lutas_bracket ON judo_lutas(evento_id, categoria_id, round, posicao_rodada);
