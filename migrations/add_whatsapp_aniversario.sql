-- Aniversário via WhatsApp: interruptor por academia + log anti-duplicidade.
-- O log evita mandar duas vezes se o envio diário rodar mais de uma vez no dia
-- (retentativa do timer, execução manual, etc.). A chave única faz o trabalho.
ALTER TABLE academias
  ADD COLUMN whatsapp_aniversario TINYINT(1) NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS whatsapp_envios (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  id_academia   INT          NOT NULL,
  tipo          VARCHAR(40)  NOT NULL,   -- 'aniversario', 'boas_vindas', ...
  referencia_id INT          NOT NULL,   -- aluno_id, mensalidade_id, ...
  data_ref      DATE         NOT NULL,   -- dia a que o envio se refere
  enviado_em    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_whatsapp_envios (id_academia, tipo, referencia_id, data_ref),
  KEY ix_whatsapp_envios_data (data_ref)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
