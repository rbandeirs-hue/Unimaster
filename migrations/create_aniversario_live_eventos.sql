-- Eventos do modo "live" de aniversário (parabéns e reações rápidas, sem texto livre).
CREATE TABLE IF NOT EXISTS aniversario_live_eventos (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  aluno_id INT NOT NULL,
  ref_mes_ano CHAR(7) NOT NULL COMMENT 'YYYY-MM do mês dos aniversariantes',
  usuario_id INT NOT NULL,
  acao VARCHAR(32) NOT NULL COMMENT 'parabens, heart, cake, party, clap',
  criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_live_aluno_ref_em (aluno_id, ref_mes_ano, criado_em)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
