-- Vínculo aluno_desconto: restringir desconto a pacotes (planos de mensalidade) específicos.
-- aplica_todos_pacotes = 1 (padrão): comportamento anterior — vale para todos os planos da academia.
-- aplica_todos_pacotes = 0: usar lista JSON em pacotes_mensalidade_ids (ids da tabela mensalidades).

ALTER TABLE aluno_desconto
ADD COLUMN aplica_todos_pacotes TINYINT(1) NOT NULL DEFAULT 1
  COMMENT '1=todos os pacotes; 0=lista em pacotes_mensalidade_ids',
ADD COLUMN pacotes_mensalidade_ids TEXT NULL
  COMMENT 'JSON array de ids da tabela mensalidades';
