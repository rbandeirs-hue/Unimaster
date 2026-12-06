-- Carteira (crédito) do aluno: usada quando um pagamento com confirmação
-- automática (gateway) é cancelado — o dinheiro já entrou, então vira crédito
-- para dar baixa em outras mensalidades. Razão em movimentos (crédito/débito);
-- o saldo é a soma dos créditos menos os débitos.
CREATE TABLE IF NOT EXISTS carteira_movimentos (
  id INT AUTO_INCREMENT PRIMARY KEY,
  aluno_id     INT NOT NULL,
  id_academia  INT NULL,
  tipo         VARCHAR(10) NOT NULL,      -- 'credito' | 'debito'
  valor        DECIMAL(10,2) NOT NULL,
  descricao    VARCHAR(255) NULL,
  origem       VARCHAR(30) NULL,          -- 'cancelamento' | 'pagamento' | 'ajuste'
  origem_id    INT NULL,
  criado_por   INT NULL,
  criado_em    DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_cm_aluno (aluno_id),
  INDEX idx_cm_acad (id_academia)
);

-- Marca a mensalidade que foi paga por confirmação automática do gateway
-- (webhook), para o cancelamento saber que deve gerar crédito na carteira.
ALTER TABLE mensalidade_aluno ADD COLUMN pago_auto TINYINT(1) NOT NULL DEFAULT 0;
