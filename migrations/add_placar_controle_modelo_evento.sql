-- Controle de placar por competição: livre (mesa pode alternar) ou fixo em unimaster / martialmatch
-- Alternativa idempotente (usa .env): python migrations/apply_placar_controle_modelo_evento.py
ALTER TABLE eventos_competicoes
  ADD COLUMN placar_controle_modelo VARCHAR(24) NOT NULL DEFAULT 'livre'
    COMMENT 'livre | unimaster (Controle 1) | martialmatch (Controle 2)';
