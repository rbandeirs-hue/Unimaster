-- Mudança de vencimento do aluno (com cobrança proporcional do período).
--
-- alunos.dia_vencimento: dia fixo de vencimento do aluno. Até aqui o dia era
-- inferido de DAY(data_vencimento) da última cobrança não cancelada, então não
-- havia como mudar o vencimento de quem estava com tudo pago (só existiam
-- cobranças pagas, e cobrança paga é histórico e não se altera). Com a coluna,
-- o dia passa a ser um dado do aluno e a geração mensal a respeita.
ALTER TABLE alunos
  ADD COLUMN dia_vencimento TINYINT UNSIGNED NULL DEFAULT NULL
  COMMENT 'Dia fixo de vencimento das mensalidades (1-31). NULL = herda da última cobrança';

-- Proporcional cobrado junto da mensalidade quando o vencimento é adiado.
-- Fica em coluna própria (e não somado em valor_original) para ser rastreável
-- na tela e substituível: mudar o vencimento de novo troca o ajuste em vez de
-- acumular em cima do anterior.
ALTER TABLE mensalidade_aluno
  ADD COLUMN ajuste_proporcional DECIMAL(10,2) NOT NULL DEFAULT 0.00
  COMMENT 'Dias extras cobrados por adiamento do vencimento (soma no valor)';

ALTER TABLE mensalidade_aluno
  ADD COLUMN ajuste_proporcional_dias SMALLINT NOT NULL DEFAULT 0
  COMMENT 'Quantidade de dias que geraram o ajuste_proporcional';
