-- Evita reenviar o push diário de “aniversariante hoje” várias vezes no mesmo dia (cron).
CREATE TABLE IF NOT EXISTS push_aniversario_dia_envio (
    aluno_id   INT NOT NULL,
    ref_dia    DATE NOT NULL,
    enviado_em DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (aluno_id, ref_dia)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
