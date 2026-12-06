-- Modo de inscrição em competições: só academias+formulário, só link/planilha avulso, ou misto.
USE unimaster;

ALTER TABLE eventos_competicoes
  ADD COLUMN inscricao_modo VARCHAR(32) NOT NULL DEFAULT 'academias_formulario'
    COMMENT 'academias_formulario | publico_avulso | misto',
  ADD COLUMN public_inscricao_token VARCHAR(64) NULL DEFAULT NULL
    COMMENT 'Token secreto para URL de inscrição pública',
  ADD UNIQUE KEY uk_ev_comp_public_token (public_inscricao_token);
