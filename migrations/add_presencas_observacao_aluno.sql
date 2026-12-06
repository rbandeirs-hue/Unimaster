-- Observação por aluno por aula (turma + data + horário).
-- Visível apenas para o próprio aluno em Minhas presenças.
-- O app também cria a tabela via _garantir_tabela_presencas_observacao_aluno em presencas.py.

CREATE TABLE IF NOT EXISTS presencas_observacao_aluno (
    id INT(11) NOT NULL AUTO_INCREMENT,
    aluno_id INT(11) NOT NULL,
    turma_id INT(11) NOT NULL,
    data_aula DATE NOT NULL,
    horario_aula TIME NOT NULL DEFAULT '00:00:00',
    observacao TEXT NULL,
    responsavel_id INT(11) NULL DEFAULT NULL,
    responsavel_nome VARCHAR(255) NULL DEFAULT NULL,
    atualizado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_obs_aluno_aula (aluno_id, turma_id, data_aula, horario_aula),
    KEY idx_obs_turma_data (turma_id, data_aula),
    KEY idx_obs_aluno (aluno_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_uca1400_ai_ci;
