-- Credenciais do gateway EFÍ (Gerencianet) por academia — API Pix (OAuth + certificado mTLS).
ALTER TABLE academias
    ADD COLUMN efi_client_id     VARCHAR(120) NULL,
    ADD COLUMN efi_client_secret VARCHAR(255) NULL,
    ADD COLUMN efi_certificate   TEXT         NULL,  -- PEM (certificado + chave) convertido do .p12
    ADD COLUMN efi_pix_key       VARCHAR(140) NULL,  -- chave Pix recebedora da conta EFÍ
    ADD COLUMN efi_ambiente      VARCHAR(20)  NULL;  -- 'homologacao' | 'producao'
