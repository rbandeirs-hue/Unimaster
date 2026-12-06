-- SEC-01: contador de tentativas no servidor (login, esqueci a senha, Zempo público).
-- Antes ficava no cookie de sessão do próprio navegador: bastava descartá-lo
-- a cada tentativa para ter tentativas ilimitadas. Só cria tabela nova.
CREATE TABLE IF NOT EXISTS limite_tentativas (
  chave         VARCHAR(190) NOT NULL PRIMARY KEY,   -- ex.: 'login:ip:1.2.3.4'
  n             INT          NOT NULL DEFAULT 0,
  desde         DATETIME     NOT NULL,               -- início da janela atual
  atualizado_em TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_limite_desde (desde)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
