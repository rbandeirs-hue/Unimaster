-- Presenças avulsas: nome + foto opcional por aula (sem cadastro de aluno/visitante).
-- O app também cria a tabela em runtime via _garantir_tabela_presencas_avulsas (presencas.py).

CREATE TABLE IF NOT EXISTS presencas_avulsas (
    id INT(11) NOT NULL AUTO_INCREMENT,
    turma_id INT(11) NOT NULL,
    data_aula DATE NOT NULL,
    horario_aula TIME NOT NULL DEFAULT '00:00:00',
    academia_id INT(11) NULL DEFAULT NULL,
    nome VARCHAR(200) NOT NULL,
    foto VARCHAR(255) NULL DEFAULT NULL,
    presente TINYINT(1) NOT NULL DEFAULT 1,
    responsavel_id INT(11) NULL DEFAULT NULL,
    responsavel_nome VARCHAR(255) NULL DEFAULT NULL,
    criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_pa_turma_data_hora (turma_id, data_aula, horario_aula),
    KEY idx_pa_academia (academia_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;
