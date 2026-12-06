-- ============================================================
-- Osaekomi no placar de Judô
-- Regras: 10-14s Yuko, 15-19s Waza-ari, 20s Ippon (fim de luta)
-- ============================================================
-- Executar no banco correto, ex.: USE unimaster; ou USE unimaster_hml;

ALTER TABLE judo_lutas
  ADD COLUMN osaekomi_ativo TINYINT(1) DEFAULT 0 COMMENT 'Osaekomi em andamento',
  ADD COLUMN osaekomi_lado VARCHAR(10) NULL COMMENT 'Quem aplica: branco ou azul (recebe os pontos)',
  ADD COLUMN osaekomi_started_at DATETIME NULL COMMENT 'Início da contagem',
  ADD COLUMN osaekomi_wazaari_concedido TINYINT(1) DEFAULT 0 COMMENT 'Já concedeu waza-ari (15-19s)',
  ADD COLUMN osaekomi_yuko_concedido TINYINT(1) DEFAULT 0 COMMENT 'Já concedeu yuko (10-14s)';

-- Se já executou a migração antiga (sem osaekomi_yuko_concedido), rode apenas:
-- ALTER TABLE judo_lutas ADD COLUMN osaekomi_yuko_concedido TINYINT(1) DEFAULT 0;
