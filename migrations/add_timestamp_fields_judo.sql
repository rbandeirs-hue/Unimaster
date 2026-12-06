-- ============================================================
-- 🥋 ADICIONAR CAMPOS DE TIMESTAMP PARA CONTROLE DE TEMPO
-- ============================================================
-- Adiciona campos necessários para calcular tempo baseado em timestamps
-- Backend será a única fonte de verdade do tempo

USE unimaster;

-- Adicionar campos de timestamp
ALTER TABLE judo_lutas
ADD COLUMN IF NOT EXISTS started_at DATETIME NULL COMMENT 'Timestamp quando a luta foi iniciada',
ADD COLUMN IF NOT EXISTS paused_at DATETIME NULL COMMENT 'Timestamp quando a luta foi pausada',
ADD COLUMN IF NOT EXISTS elapsed_time INT DEFAULT 0 COMMENT 'Tempo decorrido em segundos (acumulado)',
ADD COLUMN IF NOT EXISTS golden_score_started_at DATETIME NULL COMMENT 'Timestamp quando Golden Score iniciou';

-- Criar índices para performance
CREATE INDEX IF NOT EXISTS idx_judo_lutas_status_started ON judo_lutas(status, started_at);
CREATE INDEX IF NOT EXISTS idx_judo_lutas_em_andamento ON judo_lutas(status) WHERE status IN ('em_andamento', 'golden_score');
