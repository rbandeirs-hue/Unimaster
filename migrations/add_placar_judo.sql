-- ============================================================
-- 🥋 PLACAR DE JUDÔ - Sistema de Controle e Visualização
-- ============================================================
-- Tabelas para gerenciar lutas e placares em tempo real

USE unimaster;

-- Tabela de lutas (chaves/brackets)
CREATE TABLE IF NOT EXISTS judo_lutas (
  id INT AUTO_INCREMENT PRIMARY KEY,
  evento_id INT NOT NULL COMMENT 'Evento/competição associado',
  categoria_id INT NULL COMMENT 'Categoria da luta (opcional)',
  categoria_nome VARCHAR(255) NULL COMMENT 'Nome da categoria (cache)',
  
  -- Atletas
  atleta_branco_id INT NULL COMMENT 'ID do aluno (se cadastrado)',
  atleta_branco_nome VARCHAR(255) NOT NULL COMMENT 'Nome do atleta branco',
  atleta_branco_academia VARCHAR(255) NULL COMMENT 'Academia do atleta branco',
  
  atleta_azul_id INT NULL COMMENT 'ID do aluno (se cadastrado)',
  atleta_azul_nome VARCHAR(255) NOT NULL COMMENT 'Nome do atleta azul',
  atleta_azul_academia VARCHAR(255) NULL COMMENT 'Academia do atleta azul',
  
  -- Estado da luta
  status ENUM('aguardando', 'em_andamento', 'pausada', 'finalizada', 'cancelada') 
    NOT NULL DEFAULT 'aguardando',
  
  -- Tempo
  tempo_total_segundos INT DEFAULT 300 COMMENT 'Tempo total em segundos (padrão 5min)',
  tempo_restante_segundos INT DEFAULT 300 COMMENT 'Tempo restante em segundos',
  golden_score_ativado TINYINT(1) DEFAULT 0 COMMENT 'Golden Score ativo',
  tempo_golden_score_segundos INT DEFAULT 0 COMMENT 'Tempo decorrido no Golden Score',
  
  -- Pontuação Branco
  pontos_branco_ippon INT DEFAULT 0,
  pontos_branco_wazaari INT DEFAULT 0,
  pontos_branco_shido INT DEFAULT 0,
  pontos_branco_hansokumake TINYINT(1) DEFAULT 0,
  
  -- Pontuação Azul
  pontos_azul_ippon INT DEFAULT 0,
  pontos_azul_wazaari INT DEFAULT 0,
  pontos_azul_shido INT DEFAULT 0,
  pontos_azul_hansokumake TINYINT(1) DEFAULT 0,
  
  -- Resultado
  vencedor ENUM('branco', 'azul', 'empate') NULL COMMENT 'Vencedor da luta',
  tipo_vitoria ENUM('ippon', 'wazaari', 'hansoku_make', 'golden_score', 'desistencia') NULL,
  
  -- Controle
  id_operador INT NULL COMMENT 'Usuário que está controlando a luta',
  modo_visualizacao ENUM('controle', 'monitor') DEFAULT 'controle',
  
  -- Logs e auditoria
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  finalizada_em DATETIME NULL,
  
  CONSTRAINT fk_judo_luta_evento FOREIGN KEY (evento_id) 
    REFERENCES eventos_competicoes(id) ON DELETE CASCADE,
  CONSTRAINT fk_judo_luta_categoria FOREIGN KEY (categoria_id) 
    REFERENCES categorias(id) ON DELETE SET NULL,
  CONSTRAINT fk_judo_luta_branco FOREIGN KEY (atleta_branco_id) 
    REFERENCES alunos(id) ON DELETE SET NULL,
  CONSTRAINT fk_judo_luta_azul FOREIGN KEY (atleta_azul_id) 
    REFERENCES alunos(id) ON DELETE SET NULL,
  CONSTRAINT fk_judo_luta_operador FOREIGN KEY (id_operador) 
    REFERENCES usuarios(id) ON DELETE SET NULL,
  
  INDEX idx_evento_status (evento_id, status),
  INDEX idx_evento_categoria (evento_id, categoria_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tabela de logs de ações do placar (auditoria)
CREATE TABLE IF NOT EXISTS judo_placar_logs (
  id INT AUTO_INCREMENT PRIMARY KEY,
  luta_id INT NOT NULL,
  acao VARCHAR(50) NOT NULL COMMENT 'Ex: iniciar, pausar, ippon_branco, finalizar',
  detalhes JSON NULL COMMENT 'Detalhes da ação em JSON',
  id_usuario INT NULL COMMENT 'Usuário que executou a ação',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  
  CONSTRAINT fk_judo_log_luta FOREIGN KEY (luta_id) 
    REFERENCES judo_lutas(id) ON DELETE CASCADE,
  CONSTRAINT fk_judo_log_usuario FOREIGN KEY (id_usuario) 
    REFERENCES usuarios(id) ON DELETE SET NULL,
  
  INDEX idx_luta_created (luta_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
