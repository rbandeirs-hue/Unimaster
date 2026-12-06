-- ======================================================
-- Aluno vinculado a mais de uma academia da mesma associação
-- ======================================================
-- `alunos.id_academia` continua sendo a academia PRINCIPAL: é ela que conta nos
-- totais e relatórios, e é o que as 71 consultas existentes já usam. A tabela
-- abaixo acrescenta os vínculos adicionais, sem quebrar nada do que existe.
-- Aplicar: mysql ... < migrations/add_alunos_academias.sql
-- ======================================================

CREATE TABLE IF NOT EXISTS `alunos_academias` (
  `id` INT(11) NOT NULL AUTO_INCREMENT,
  `aluno_id` INT(11) NOT NULL,
  `academia_id` INT(11) NOT NULL,
  `principal` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 = academia de origem (espelha alunos.id_academia)',
  `criado_em` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `criado_por` INT(11) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_aluno_academia` (`aluno_id`, `academia_id`),
  KEY `idx_aa_academia` (`academia_id`),
  CONSTRAINT `fk_aa_aluno` FOREIGN KEY (`aluno_id`) REFERENCES `alunos` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_aa_academia` FOREIGN KEY (`academia_id`) REFERENCES `academias` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;

-- Semeia com o vínculo que já existe hoje, marcando-o como principal.
INSERT IGNORE INTO `alunos_academias` (`aluno_id`, `academia_id`, `principal`)
SELECT `id`, `id_academia`, 1 FROM `alunos` WHERE `id_academia` IS NOT NULL;
