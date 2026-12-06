-- Link de matrícula no pré-cadastro: valor da matrícula por academia + cobrança no pré-cadastro.
ALTER TABLE academias ADD COLUMN valor_matricula DECIMAL(10,2) NULL;
ALTER TABLE pre_cadastro
    ADD COLUMN matricula_valor      DECIMAL(10,2) NULL,
    ADD COLUMN matricula_gateway    VARCHAR(20)   NULL,
    ADD COLUMN matricula_payment_id VARCHAR(120)  NULL,
    ADD COLUMN matricula_link       TEXT          NULL,
    ADD COLUMN matricula_qrcode     MEDIUMTEXT    NULL,
    ADD COLUMN matricula_copia_cola TEXT          NULL,
    ADD COLUMN matricula_status     VARCHAR(20)   NULL;
