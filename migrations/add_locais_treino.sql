-- Locais de treino por academia (escolas, projetos, CTs) — cada um com professor.
-- Usados nas inscrições de eventos para registrar de onde o atleta vem.
CREATE TABLE IF NOT EXISTS locais_treino (
  id INT(11) NOT NULL AUTO_INCREMENT,
  academia_id INT(11) NOT NULL,
  nome VARCHAR(150) NOT NULL,
  professor_id INT(11) DEFAULT NULL,
  ativo TINYINT(1) NOT NULL DEFAULT 1,
  criado_em DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_lt_academia (academia_id),
  CONSTRAINT fk_lt_academia FOREIGN KEY (academia_id) REFERENCES academias(id) ON DELETE CASCADE,
  CONSTRAINT fk_lt_professor FOREIGN KEY (professor_id) REFERENCES professores(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;
