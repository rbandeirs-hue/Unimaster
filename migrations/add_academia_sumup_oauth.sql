-- Conexão OAuth da SumUp por academia (opção "Conectar conta SumUp"), alternativa à
-- chave secreta manual. Guarda os tokens do merchant conectado; o merchant_code
-- reutiliza a coluna sumup_merchant_code. sumup_conexao = 'key' | 'oauth'.
ALTER TABLE academias
    ADD COLUMN sumup_oauth_access_token  TEXT        NULL,
    ADD COLUMN sumup_oauth_refresh_token TEXT        NULL,
    ADD COLUMN sumup_oauth_expira_em     DATETIME    NULL,
    ADD COLUMN sumup_conexao             VARCHAR(10) NULL DEFAULT 'key';
