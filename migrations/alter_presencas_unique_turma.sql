-- Presenças independentes por turma e horário:
-- mesmo aluno, mesmo dia, turmas/horários diferentes = linhas diferentes.
-- Problema com UNIQUE (aluno_id, data_presenca): o 2º INSERT do dia faz ON DUPLICATE KEY UPDATE
-- e sobrescreve a chamada anterior.
--
-- Execute no MySQL/MariaDB (ajuste o nome do índice antigo se for diferente: SHOW INDEX FROM presencas;)

-- 1) Preencher turma_id ausente a partir do cadastro do aluno
UPDATE presencas p
INNER JOIN alunos a ON a.id = p.aluno_id
SET p.turma_id = COALESCE(p.turma_id, a.TurmaID)
WHERE p.turma_id IS NULL AND a.TurmaID IS NOT NULL;

-- 2) Adicionar horário da aula na presença (se não existir)
ALTER TABLE presencas
    ADD COLUMN horario_aula TIME NOT NULL DEFAULT '00:00:00' AFTER data_presenca;

-- 3) Backfill do horário a partir da turma (quando possível)
UPDATE presencas p
INNER JOIN turmas t ON t.TurmaID = p.turma_id
SET p.horario_aula = COALESCE(t.hora_inicio, '00:00:00')
WHERE p.horario_aula IS NULL OR p.horario_aula = '00:00:00';

-- 4) Remover índices únicos antigos
ALTER TABLE presencas DROP INDEX uk_presenca_aluno_data;
ALTER TABLE presencas DROP INDEX uk_presenca_aluno_turma_data;

-- 5) Índice único por aluno + turma + data + horário
ALTER TABLE presencas
    ADD UNIQUE KEY uk_presenca_aluno_turma_data_hora (aluno_id, turma_id, data_presenca, horario_aula);

-- 6) Índices auxiliares
ALTER TABLE presencas ADD INDEX idx_presencas_turma (turma_id);
ALTER TABLE presencas ADD INDEX idx_presencas_turma_data_hora (turma_id, data_presenca, horario_aula);
