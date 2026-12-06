-- Adiciona o telefone do responsável financeiro do aluno.
-- Usado nas cobranças online (ex.: pré-preenchimento do checkout InfinitePay).
ALTER TABLE alunos
    ADD COLUMN responsavel_financeiro_telefone VARCHAR(20) NULL
    AFTER responsavel_financeiro_cpf;
