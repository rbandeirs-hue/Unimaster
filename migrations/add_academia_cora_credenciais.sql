-- Credenciais do gateway Cora por academia (autenticação mTLS).
-- Apenas configuração; a geração de cobrança Cora é um passo posterior.
ALTER TABLE academias
    ADD COLUMN cora_client_id   VARCHAR(120) NULL,
    ADD COLUMN cora_ambiente    VARCHAR(20)  NULL,
    ADD COLUMN cora_certificate TEXT         NULL,
    ADD COLUMN cora_private_key TEXT         NULL;
