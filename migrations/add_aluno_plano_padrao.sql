-- Pacote (plano de mensalidade) padrão do aluno.
--
-- A geração mensal replica o `mensalidade_id` da última cobrança, então trocar
-- de pacote só valia a partir do momento em que alguém editasse uma cobrança.
-- Com a coluna, a troca vira uma decisão do aluno: pode valer já na cobrança
-- que está sendo paga ou só nas próximas, e a geração respeita a escolha.
ALTER TABLE alunos
  ADD COLUMN plano_mensalidade_id INT(11) NULL DEFAULT NULL
  COMMENT 'Pacote padrão do aluno (mensalidades.id). NULL = herda da última cobrança';

ALTER TABLE alunos
  ADD INDEX idx_alunos_plano_mensalidade (plano_mensalidade_id);
