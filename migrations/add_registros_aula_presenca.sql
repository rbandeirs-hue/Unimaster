-- Metadados por aula registrada na chamada:
-- observação geral da aula + plano de aula (texto e arquivo).

CREATE TABLE IF NOT EXISTS registros_aula_presenca (
    id INT(11) NOT NULL AUTO_INCREMENT,
    turma_id INT(11) NOT NULL,
    academia_id INT(11) NULL DEFAULT NULL,
    data_aula DATE NOT NULL,
    horario_aula TIME NOT NULL DEFAULT '00:00:00',
    observacao TEXT NULL DEFAULT NULL,
    plano_aula_texto LONGTEXT NULL DEFAULT NULL,
    plano_aula_arquivo VARCHAR(255) NULL DEFAULT NULL,
    plano_aula_arquivo_original VARCHAR(255) NULL DEFAULT NULL,
    responsavel_id INT(11) NULL DEFAULT NULL,
    responsavel_nome VARCHAR(255) NULL DEFAULT NULL,
    criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    atualizado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_registro_aula_turma_data_hora (turma_id, data_aula, horario_aula),
    KEY idx_registro_aula_data (data_aula),
    KEY idx_registro_aula_turma (turma_id),
    CONSTRAINT fk_registro_aula_turma FOREIGN KEY (turma_id) REFERENCES turmas (TurmaID) ON DELETE CASCADE,
    CONSTRAINT fk_registro_aula_academia FOREIGN KEY (academia_id) REFERENCES academias (id) ON DELETE SET NULL,
    CONSTRAINT fk_registro_aula_usuario FOREIGN KEY (responsavel_id) REFERENCES usuarios (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;
