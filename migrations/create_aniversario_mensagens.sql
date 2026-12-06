-- Mensagens de aniversário (academia/professor ↔ aluno), thread por mês (ref_mes_ano = YYYY-MM).
CREATE TABLE IF NOT EXISTS aniversario_mensagens (
  id INT AUTO_INCREMENT PRIMARY KEY,
  aluno_id INT NOT NULL,
  academia_id INT NOT NULL,
  ref_mes_ano CHAR(7) NOT NULL COMMENT 'YYYY-MM do mês exibido (aniversariantes do mês)',
  remetente ENUM('staff','aluno') NOT NULL,
  usuario_id INT NULL,
  corpo VARCHAR(2000) NOT NULL,
  parent_id INT NULL,
  criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_aniv_aluno_ref (aluno_id, ref_mes_ano),
  KEY idx_aniv_acad (academia_id),
  KEY idx_aniv_parent (parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
