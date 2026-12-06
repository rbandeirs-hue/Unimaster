-- Permite que um mesmo usuário seja professor em mais de uma academia.
-- Troca a unicidade global de usuario_id por unicidade por (usuario_id, id_academia).
-- A ordem importa: cria-se o índice composto ANTES de remover o antigo, pois o
-- índice unq_professor_usuario é usado por uma foreign key (usuario_id). O índice
-- composto cobre usuario_id como prefixo, permitindo que a FK passe a usá-lo.
ALTER TABLE professores ADD UNIQUE KEY unq_professor_usuario_academia (usuario_id, id_academia);
ALTER TABLE professores DROP INDEX unq_professor_usuario;
