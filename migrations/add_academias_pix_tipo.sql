-- =========================================================================
-- Tipo da chave PIX da academia.
--
-- Sem ele o sistema tinha de adivinhar pelo formato — e 11 dígitos é ambíguo:
-- CPF e celular brasileiro têm o mesmo tamanho. Um celular digitado sem
-- pontuação virava CPF no BR Code, e o banco respondia que a chave não existe.
-- Com o tipo declarado não há palpite: telefone sai em +55DDDNÚMERO, CPF/CNPJ
-- saem só com dígitos, e-mail e chave aleatória saem como estão.
--
-- Valores: 'cpf', 'cnpj', 'telefone', 'email', 'aleatoria'.
-- NULL = cadastro anterior a esta coluna; o código cai na detecção automática.
--
-- Executar: mysql -u USUARIO -p unimaster < migrations/add_academias_pix_tipo.sql
-- Pode rodar mais de uma vez.
-- =========================================================================

ALTER TABLE academias
  ADD COLUMN IF NOT EXISTS pix_tipo VARCHAR(12) DEFAULT NULL
      COMMENT 'Tipo da chave PIX: cpf, cnpj, telefone, email ou aleatoria';
