-- Formas de pagamento por academia + vínculo na receita
CREATE TABLE IF NOT EXISTS formas_pagamento (
    id INT(11) NOT NULL AUTO_INCREMENT,
    id_academia INT(11) NOT NULL,
    nome VARCHAR(80) NOT NULL,
    ordem INT(11) NOT NULL DEFAULT 0,
    ativo TINYINT(1) NOT NULL DEFAULT 1,
    criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_fp_academia_nome (id_academia, nome),
    INDEX idx_fp_academia (id_academia),
    CONSTRAINT fk_fp_academia FOREIGN KEY (id_academia) REFERENCES academias (id) ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;

-- Catálogo na associação + ativação por academia (novo fluxo):
--   migrations/add_formas_pagamento_catalogo.sql
--
-- Se a tabela existir mas tiver 0 linhas, popular formas padrão:
--   migrations/seed_formas_pagamento_todas_academias.sql
--
-- Colunas em mensalidade_aluno / receitas para gravar a forma ao quitar:
-- execute o script idempotente (recomendado):
--   migrations/ensure_formas_pagamento_columns.sql
-- Ou manualmente (erro se já existir):
-- ALTER TABLE mensalidade_aluno ADD COLUMN id_forma_pagamento INT(11) NULL DEFAULT NULL COMMENT 'Forma ao quitar' AFTER valor_pago;
-- ALTER TABLE receitas ADD COLUMN id_forma_pagamento INT(11) NULL DEFAULT NULL;
