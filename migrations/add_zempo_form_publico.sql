-- ======================================================
-- Formulário público do Zempo (aluno -> academia -> associação)
-- ======================================================
-- Cada associação ganha um token para o link público. O aluno preenche,
-- a academia confere, a associação aprova e migra.
-- Aplicar: mysql ... < migrations/add_zempo_form_publico.sql
-- ======================================================

ALTER TABLE `associacoes`
  ADD COLUMN `zempo_form_token` VARCHAR(64) DEFAULT NULL COMMENT 'Token do link público do formulário Zempo';

CREATE UNIQUE INDEX `uq_assoc_zempo_form_token` ON `associacoes` (`zempo_form_token`);

-- Novo ciclo de vida da solicitação:
--   aguardando_academia   -> aluno enviou pelo formulário público
--   aguardando_associacao -> academia conferiu os dados
--   migrada / rejeitada / erro
-- 'pendente' e 'aprovada' ficam por compatibilidade com o que já existe.
ALTER TABLE `zempo_solicitacoes`
  MODIFY COLUMN `status` ENUM(
    'pendente', 'aprovada', 'aguardando_academia', 'aguardando_associacao',
    'rejeitada', 'migrada', 'erro'
  ) NOT NULL DEFAULT 'aguardando_academia';

ALTER TABLE `zempo_solicitacoes`
  ADD COLUMN `origem` VARCHAR(20) NOT NULL DEFAULT 'academia'
      COMMENT 'academia = solicitado internamente; formulario = veio do link público',
  ADD COLUMN `conferido_por` INT(11) DEFAULT NULL COMMENT 'Usuário da academia que conferiu',
  ADD COLUMN `conferido_em` DATETIME DEFAULT NULL;
