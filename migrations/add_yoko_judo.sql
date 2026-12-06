-- ============================================================
-- 🥋 Adicionar Yoko ao placar de Judô
-- ============================================================
USE unimaster;

ALTER TABLE judo_lutas ADD COLUMN pontos_branco_yoko INT DEFAULT 0;
ALTER TABLE judo_lutas ADD COLUMN pontos_azul_yoko INT DEFAULT 0;
