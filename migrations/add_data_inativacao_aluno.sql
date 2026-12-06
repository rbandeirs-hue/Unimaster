-- Data em que o aluno foi inativado/deu baixa (para medir baixas/churn por período).
-- Preenchida ao inativar/desistir; limpa ao reativar.
ALTER TABLE alunos ADD COLUMN data_inativacao DATE NULL;
