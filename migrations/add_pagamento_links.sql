-- Links curtos de pagamento.
-- O link enviado por WhatsApp aponta para /p/<token> no nosso domínio, e o
-- redirecionamento busca a URL do gateway na hora do clique. Assim a mensagem
-- fica curta e o link continua válido mesmo se a cobrança for reemitida.
CREATE TABLE IF NOT EXISTS pagamento_links (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  token         VARCHAR(16)  NOT NULL,
  origem        VARCHAR(20)  NOT NULL,          -- 'mensalidade' | 'avulsa'
  registro_id   INT          NOT NULL,
  id_academia   INT          NULL,
  acessos       INT          NOT NULL DEFAULT 0,
  ultimo_acesso DATETIME     NULL,
  criado_em     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_pagamento_links_token (token),
  UNIQUE KEY uk_pagamento_links_registro (origem, registro_id),
  KEY ix_pagamento_links_academia (id_academia)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
