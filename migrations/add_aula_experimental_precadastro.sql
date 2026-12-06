-- Marca, no pré-cadastro público, o interesse da pessoa em fazer aula experimental.
ALTER TABLE pre_cadastro ADD COLUMN aula_experimental TINYINT(1) NOT NULL DEFAULT 0;
