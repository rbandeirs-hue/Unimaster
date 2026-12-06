-- Permite o mesmo CPF de responsável financeiro em mais de um aluno / pré-cadastro.
-- Se o nome do índice for diferente, rode: SHOW INDEX FROM alunos WHERE Column_name = 'responsavel_financeiro_cpf';
-- e substitua abaixo.

-- Alunos (exemplos comuns de nome — comente o que não existir na sua base)
-- ALTER TABLE alunos DROP INDEX unq_responsavel_financeiro_cpf;
-- ALTER TABLE alunos DROP INDEX uk_responsavel_financeiro_cpf;
-- ALTER TABLE alunos DROP INDEX responsavel_financeiro_cpf;

-- Pré-cadastro
-- ALTER TABLE pre_cadastro DROP INDEX unq_responsavel_financeiro_cpf;

-- Recomendado: use o script idempotente
--   ./venv/bin/python3 migrations/executar_drop_unique_responsavel_financeiro_cpf.py
