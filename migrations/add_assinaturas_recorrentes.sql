-- Assinaturas recorrentes (cobrança automática no cartão) por aluno.
-- Usada com Asaas (link de pagamento recorrente) e Mercado Pago (preapproval).
CREATE TABLE IF NOT EXISTS assinaturas_recorrentes (
  id INT AUTO_INCREMENT PRIMARY KEY,
  aluno_id INT NOT NULL,
  id_academia INT NULL,
  gateway VARCHAR(20) NOT NULL,                 -- 'asaas' | 'mercadopago'
  subscription_id VARCHAR(120) NULL,            -- id da assinatura/link no gateway
  checkout_url TEXT NULL,                        -- link de inscrição/autorização (hospedado)
  valor DECIMAL(10,2) NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'pendente', -- pendente | ativa | cancelada
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  atualizado_em TIMESTAMP NULL DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_aluno (aluno_id),
  KEY idx_academia (id_academia),
  KEY idx_sub (subscription_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
