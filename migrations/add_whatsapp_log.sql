-- Log de envios de WhatsApp — alimenta o painel da academia (mensagens no mês,
-- taxa de entrega, falhas e a lista "Últimos envios"). Antes só existia
-- `whatsapp_envios`, que registra apenas aniversários (anti-duplicidade). Este
-- log é granular: uma linha por destinatário, agrupável por `lote_id`.
CREATE TABLE IF NOT EXISTS whatsapp_log (
  id           INT AUTO_INCREMENT PRIMARY KEY,
  id_academia  INT NOT NULL,
  tipo         VARCHAR(40) NOT NULL,          -- lembrete_vencimento | aviso | aniversario | teste | confirmacao_pagamento | boas_vindas | ...
  lote_id      VARCHAR(40) NULL,              -- agrupa um disparo em massa (avisos, lote de lembretes)
  aluno_id     INT NULL,
  telefone     VARCHAR(30) NULL,
  status       VARCHAR(20) NOT NULL,          -- entregue | falha | sem_numero
  erro         VARCHAR(255) NULL,
  criado_em    DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX ix_wl_acad_data (id_academia, criado_em),
  INDEX ix_wl_lote (id_academia, lote_id)
);

-- Quando a sessão foi pareada (para "Sessão ativa desde" no painel).
ALTER TABLE academias ADD COLUMN whatsapp_conectado_em DATETIME NULL;
