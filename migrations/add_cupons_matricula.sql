-- Cupons de desconto de matrícula.
CREATE TABLE IF NOT EXISTS cupons_matricula (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NOT NULL,
  codigo VARCHAR(40) NOT NULL,
  tipo VARCHAR(12) NOT NULL DEFAULT 'percentual',   -- 'percentual' | 'valor'
  valor DECIMAL(10,2) NOT NULL DEFAULT 0,
  uso VARCHAR(10) NOT NULL DEFAULT 'todos',          -- 'todos' | 'unico'
  validade_inicio DATE NULL,
  validade_fim DATE NULL,
  mostrar_form TINYINT(1) NOT NULL DEFAULT 0,
  ativo TINYINT(1) NOT NULL DEFAULT 1,
  usos INT NOT NULL DEFAULT 0,
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_acad (id_academia),
  UNIQUE KEY uq_acad_codigo (id_academia, codigo)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE pre_cadastro
  ADD COLUMN matricula_valor_original DECIMAL(10,2) NULL,
  ADD COLUMN matricula_desconto       DECIMAL(10,2) NULL,
  ADD COLUMN matricula_cupom          VARCHAR(40)   NULL;
