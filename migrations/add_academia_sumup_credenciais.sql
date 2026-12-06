-- Credenciais do gateway SumUp por academia.
-- A SumUp usa uma API key (sup_sk_...) como Bearer e um merchant code por conta.
-- Diferente dos demais, os pagamentos online da SumUp usam o widget JS de cartão:
-- geramos um "checkout" e hospedamos uma página com o widget (cartão/PIX/boleto).
-- Recorrência: cartão salvo (customer + token) — cobrança mensal disparada por nós.
ALTER TABLE academias
    ADD COLUMN sumup_api_key       VARCHAR(255) NULL,               -- chave secreta (sup_sk_...)
    ADD COLUMN sumup_merchant_code VARCHAR(64)  NULL,               -- merchant code (ex.: MXXXXXX)
    ADD COLUMN sumup_ambiente      VARCHAR(20)  NULL DEFAULT 'producao', -- 'producao' | 'sandbox' (informativo)
    ADD COLUMN sumup_habilitado    TINYINT(1)   NOT NULL DEFAULT 0;

-- Guarda o id do cliente SumUp (customer) do aluno para recorrência por cartão salvo.
ALTER TABLE alunos
    ADD COLUMN sumup_customer_id VARCHAR(64) NULL;
