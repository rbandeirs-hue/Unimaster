-- Estado de leitura/ocultação das notificações in-app (cabeçalho).
CREATE TABLE IF NOT EXISTS in_app_notif_estado (
  usuario_id INT NOT NULL,
  ref_tipo     VARCHAR(32) NOT NULL DEFAULT 'parabens_live',
  ref_id       BIGINT UNSIGNED NOT NULL COMMENT 'ex.: aniversario_live_eventos.id',
  lida         TINYINT(1) NOT NULL DEFAULT 0,
  oculta       TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 = removida da lista (Limpar lidas)',
  atualizado_em DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (usuario_id, ref_tipo, ref_id),
  KEY idx_usuario_lida_oculta (usuario_id, lida, oculta)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
