-- =========================================================================
-- Chave PIX própria da academia — a que o aluno vê como segunda opção de
-- pagamento na página do link.
--
-- Não confundir com `efi_pix_key`: aquela é credencial da integração EFÍ e só
-- vale quando o gateway escolhido é a EFÍ. Estas colunas são a chave da
-- academia mesmo, usada para montar um PIX copia-e-cola independente do
-- gateway — é o que continua funcionando quando o gateway está fora.
--
-- Os tamanhos seguem o padrão do BR Code (EMV/Pix):
--   pix_beneficiario -> campo 59, máximo 25 caracteres
--   pix_cidade       -> campo 60, máximo 15 caracteres
--
-- Executar: mysql -u USUARIO -p unimaster < migrations/add_academias_pix_manual.sql
-- Pode rodar mais de uma vez: IF NOT EXISTS ignora o que já existe.
-- =========================================================================

ALTER TABLE academias
  ADD COLUMN IF NOT EXISTS pix_chave VARCHAR(140) DEFAULT NULL
      COMMENT 'Chave PIX da academia mostrada ao aluno (CPF/CNPJ, e-mail, telefone ou aleatoria)',
  ADD COLUMN IF NOT EXISTS pix_beneficiario VARCHAR(25) DEFAULT NULL
      COMMENT 'Nome do recebedor no BR Code (campo 59, ate 25 caracteres)',
  ADD COLUMN IF NOT EXISTS pix_cidade VARCHAR(15) DEFAULT NULL
      COMMENT 'Cidade do recebedor no BR Code (campo 60, ate 15 caracteres)';
