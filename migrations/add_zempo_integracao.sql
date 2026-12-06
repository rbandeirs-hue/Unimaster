-- ======================================================
-- Integração Zempo (CBJ) — solicitação + migração de atletas
-- ======================================================
-- Credenciais ficam na ASSOCIAÇÃO: um código de clube (CLxxxxx) cobre
-- todas as academias vinculadas a ela.
-- Aplicar: mysql ... < migrations/add_zempo_integracao.sql
-- ======================================================

ALTER TABLE `associacoes`
  ADD COLUMN `zempo_codigo` VARCHAR(30) DEFAULT NULL COMMENT 'Código de acesso Zempo do clube (ex.: CL00947)',
  ADD COLUMN `zempo_senha` VARCHAR(255) DEFAULT NULL COMMENT 'Senha do acesso Zempo',
  ADD COLUMN `zempo_habilitado` TINYINT(1) NOT NULL DEFAULT 0,
  ADD COLUMN `zempo_clube_id` VARCHAR(20) DEFAULT NULL COMMENT 'ID numérico do clube no Zempo (ex.: 947)',
  ADD COLUMN `zempo_federacao_id` VARCHAR(20) DEFAULT NULL COMMENT 'ID da federação no Zempo (ex.: 25 = PE)';

-- Fila de solicitações: academia solicita, associação migra.
CREATE TABLE IF NOT EXISTS `zempo_solicitacoes` (
  `id` INT(11) NOT NULL AUTO_INCREMENT,
  `aluno_id` INT(11) NOT NULL,
  `id_academia` INT(11) DEFAULT NULL,
  `id_associacao` INT(11) DEFAULT NULL,
  `status` ENUM('pendente','aprovada','rejeitada','migrada','erro') NOT NULL DEFAULT 'pendente',
  `solicitado_por` INT(11) DEFAULT NULL,
  `solicitado_em` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `processado_por` INT(11) DEFAULT NULL,
  `processado_em` DATETIME DEFAULT NULL,
  `zempo_id` VARCHAR(20) DEFAULT NULL COMMENT 'ID da pessoa no Zempo (ex.: 183679)',
  `zempo_numero` VARCHAR(30) DEFAULT NULL COMMENT 'Número de registro (ex.: JU183679)',
  `mensagem` TEXT DEFAULT NULL COMMENT 'Erro ou observação do processamento',
  PRIMARY KEY (`id`),
  KEY `idx_zempo_sol_aluno` (`aluno_id`),
  KEY `idx_zempo_sol_status` (`status`),
  KEY `idx_zempo_sol_assoc` (`id_associacao`, `status`),
  CONSTRAINT `fk_zempo_sol_aluno` FOREIGN KEY (`aluno_id`) REFERENCES `alunos` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;

-- alunos.zempo (número) e alunos.link_zempo já existem. Falta o carimbo do sync.
ALTER TABLE `alunos`
  ADD COLUMN `zempo_id` VARCHAR(20) DEFAULT NULL COMMENT 'ID numérico da pessoa no Zempo',
  ADD COLUMN `zempo_sincronizado_em` DATETIME DEFAULT NULL;
