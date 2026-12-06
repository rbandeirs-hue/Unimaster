-- Catálogo de formas na associação; cada academia só ativa/desativa (via formas_pagamento.id_catalogo).
-- Executar no schema unimaster após add_formas_pagamento.sql

CREATE TABLE IF NOT EXISTS formas_pagamento_catalogo (
    id INT(11) NOT NULL AUTO_INCREMENT,
    id_associacao INT(11) NOT NULL,
    nome VARCHAR(80) NOT NULL,
    ordem INT(11) NOT NULL DEFAULT 0,
    criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_cat_assoc_nome (id_associacao, nome),
    INDEX idx_cat_assoc (id_associacao),
    CONSTRAINT fk_cat_assoc FOREIGN KEY (id_associacao) REFERENCES associacoes (id) ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;

-- Ligação academia ↔ item do catálogo (novas linhas); legado continua com id_catalogo NULL
ALTER TABLE formas_pagamento
    ADD COLUMN id_catalogo INT(11) NULL DEFAULT NULL COMMENT 'NULL = forma só desta academia (legado)' AFTER id_academia;

ALTER TABLE formas_pagamento
    ADD INDEX idx_fp_catalogo (id_catalogo),
    ADD CONSTRAINT fk_fp_catalogo FOREIGN KEY (id_catalogo) REFERENCES formas_pagamento_catalogo (id) ON DELETE CASCADE ON UPDATE CASCADE;

-- Evita duplicar o mesmo item do catálogo na mesma academia
ALTER TABLE formas_pagamento
    ADD UNIQUE KEY uk_fp_acad_catalogo (id_academia, id_catalogo);
