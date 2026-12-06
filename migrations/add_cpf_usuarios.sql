-- Adiciona coluna cpf em usuarios para login por CPF.
-- CPF armazenado normalizado (somente dígitos) para evitar divergência de máscara.

ALTER TABLE usuarios
    ADD COLUMN cpf VARCHAR(14) NULL UNIQUE AFTER email;

-- Backfill a partir de alunos (CPF do próprio usuário, normalizado).
UPDATE usuarios u
JOIN alunos a ON a.usuario_id = u.id
SET u.cpf = REGEXP_REPLACE(a.cpf, '[^0-9]', '')
WHERE u.cpf IS NULL
  AND a.cpf IS NOT NULL
  AND a.cpf <> ''
  AND CHAR_LENGTH(REGEXP_REPLACE(a.cpf, '[^0-9]', '')) = 11;

-- Backfill a partir de professores (apenas se ainda não tem CPF preenchido).
UPDATE usuarios u
JOIN professores p ON p.usuario_id = u.id
SET u.cpf = REGEXP_REPLACE(p.cpf, '[^0-9]', '')
WHERE u.cpf IS NULL
  AND p.cpf IS NOT NULL
  AND p.cpf <> ''
  AND CHAR_LENGTH(REGEXP_REPLACE(p.cpf, '[^0-9]', '')) = 11;
