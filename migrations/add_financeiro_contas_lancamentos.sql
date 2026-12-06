-- =====================================================================
-- Núcleo do módulo financeiro: contas, razão (lançamentos), transferências,
-- auditoria, configuração de modo, fechamento e conciliação.
-- =====================================================================
-- Por que um razão novo em vez de mexer em `receitas`/`despesas`:
--   . `receitas` (293 linhas) e `despesas` (3) já estão em produção e são
--     lidas por dashboard, relatórios e histórico. Alterá-las quebraria
--     leitura existente.
--   . Elas não sabem ONDE o dinheiro está — só a forma de pagamento, que é
--     um rótulo (`formas_pagamento`), não uma conta.
--   . Elas não têm status: existir = ter entrado no caixa. Não há pendente,
--     estornado nem cancelado rastreável (hoje o cancelamento é DELETE).
-- `fin_lancamentos` passa a ser a fonte central de verdade do saldo, e cada
-- linha aponta de volta para o registro de origem (mensalidade, cobrança,
-- receita ou despesa legada), preservando o que já existe.
-- =====================================================================

-- ------------------------------------------------------------- contas
CREATE TABLE IF NOT EXISTS fin_contas (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NOT NULL,
  nome VARCHAR(120) NOT NULL,
  tipo ENUM('caixa','banco','pix','cartao','carteira','outra') NOT NULL DEFAULT 'outra',
  saldo_inicial DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  data_saldo_inicial DATE NULL,
  ativo TINYINT(1) NOT NULL DEFAULT 1,
  observacao TEXT NULL,
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  criado_por INT NULL,
  atualizado_em TIMESTAMP NULL DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_conta_academia (id_academia),
  KEY idx_conta_ativo (id_academia, ativo)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- -------------------------------------------------------- categorias
CREATE TABLE IF NOT EXISTS fin_categorias (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NULL,                 -- NULL = categoria do sistema
  nome VARCHAR(120) NOT NULL,
  natureza ENUM('entrada','saida') NOT NULL,
  ativo TINYINT(1) NOT NULL DEFAULT 1,
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_cat_academia (id_academia, natureza)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ------------------------------------------------------- lançamentos
-- O razão. Toda movimentação de dinheiro vira uma linha aqui.
CREATE TABLE IF NOT EXISTS fin_lancamentos (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NOT NULL,
  id_conta INT NOT NULL,
  sentido ENUM('entrada','saida') NOT NULL,
  valor DECIMAL(12,2) NOT NULL,

  -- competência é o mês a que a movimentação se refere; efetivação é quando
  -- o dinheiro de fato entrou ou saiu. As duas datas divergem com frequência.
  data_competencia DATE NOT NULL,
  data_efetivacao DATE NULL,

  status ENUM('pendente','efetivado','cancelado','estornado') NOT NULL DEFAULT 'pendente',
  descricao VARCHAR(255) NOT NULL,
  id_categoria INT NULL,
  id_forma_pagamento INT NULL,          -- rótulo do meio (Pix, dinheiro...)

  -- de onde veio: liga o razão ao módulo que originou a movimentação
  origem ENUM('mensalidade','cobranca_avulsa','receita','despesa','transferencia',
              'evento','ajuste','estorno','manual') NOT NULL DEFAULT 'manual',
  origem_id INT NULL,
  id_aluno INT NULL,
  id_responsavel INT NULL,

  -- estorno aponta para o lançamento que está revertendo, e o revertido
  -- aponta de volta para o estorno. O original NÃO muda de status: ele
  -- aconteceu, e quem o neutraliza é o lançamento contrário. Tirá-lo da soma
  -- descontaria o valor duas vezes.
  id_lancamento_origem INT NULL,
  id_estorno INT NULL,
  id_transferencia INT NULL,

  comprovante_url VARCHAR(255) NULL,
  observacoes TEXT NULL,
  criado_por INT NULL,
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  atualizado_por INT NULL,
  atualizado_em TIMESTAMP NULL DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP,

  KEY idx_lanc_academia (id_academia, status),
  KEY idx_lanc_conta (id_conta, status),
  KEY idx_lanc_competencia (id_academia, data_competencia),
  KEY idx_lanc_efetivacao (id_academia, data_efetivacao),
  KEY idx_lanc_origem (origem, origem_id),
  KEY idx_lanc_aluno (id_aluno),
  KEY idx_lanc_transf (id_transferencia)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ----------------------------------------------------- transferências
-- Um par de lançamentos ligados. Não é receita nem despesa: o patrimônio
-- total não muda, só a conta onde o dinheiro está.
CREATE TABLE IF NOT EXISTS fin_transferencias (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NOT NULL,
  id_conta_origem INT NOT NULL,
  id_conta_destino INT NOT NULL,
  valor DECIMAL(12,2) NOT NULL,
  data DATE NOT NULL,
  descricao VARCHAR(255) NULL,
  status ENUM('efetivada','cancelada') NOT NULL DEFAULT 'efetivada',
  criado_por INT NULL,
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_transf_academia (id_academia, data)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------- auditoria
-- Movimentação financeira não some: o que muda fica registrado aqui.
CREATE TABLE IF NOT EXISTS fin_auditoria (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NULL,
  entidade VARCHAR(40) NOT NULL,        -- fin_lancamentos, fin_contas, fin_config...
  entidade_id INT NULL,
  acao VARCHAR(40) NOT NULL,            -- criar, efetivar, cancelar, estornar, editar...
  valor_anterior DECIMAL(12,2) NULL,
  valor_novo DECIMAL(12,2) NULL,
  status_anterior VARCHAR(30) NULL,
  status_novo VARCHAR(30) NULL,
  motivo TEXT NULL,
  detalhes TEXT NULL,                   -- JSON livre com o resto do diff
  usuario_id INT NULL,
  ip VARCHAR(45) NULL,
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_aud_entidade (entidade, entidade_id),
  KEY idx_aud_academia (id_academia, criado_em)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ------------------------------------------------------- configuração
-- Modo do controle financeiro, por academia.
CREATE TABLE IF NOT EXISTS fin_config (
  id_academia INT PRIMARY KEY,
  modo ENUM('desativado','parcial','total') NOT NULL DEFAULT 'desativado',
  -- a virada para 'total' exige conciliação prévia; guarda quem liberou
  validado_em TIMESTAMP NULL,
  validado_por INT NULL,
  atualizado_em TIMESTAMP NULL DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP,
  atualizado_por INT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- --------------------------------------------------- fechamento mensal
CREATE TABLE IF NOT EXISTS fin_fechamentos (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NOT NULL,
  ano SMALLINT NOT NULL,
  mes TINYINT NOT NULL,
  status ENUM('fechado','reaberto') NOT NULL DEFAULT 'fechado',
  saldo_final DECIMAL(12,2) NULL,
  fechado_por INT NULL,
  fechado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  reaberto_por INT NULL,
  reaberto_em TIMESTAMP NULL,
  motivo_reabertura TEXT NULL,
  UNIQUE KEY uq_fech (id_academia, ano, mes)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ------------------------------------------------------- conciliação
CREATE TABLE IF NOT EXISTS fin_conciliacoes (
  id INT AUTO_INCREMENT PRIMARY KEY,
  id_academia INT NOT NULL,
  id_conta INT NOT NULL,
  data_referencia DATE NOT NULL,
  saldo_sistema DECIMAL(12,2) NOT NULL,
  saldo_real DECIMAL(12,2) NOT NULL,
  diferenca DECIMAL(12,2) NOT NULL,
  id_lancamento_ajuste INT NULL,        -- o ajuste gerado, quando houver
  justificativa TEXT NULL,
  criado_por INT NULL,
  criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_conc_conta (id_conta, data_referencia)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ------------------------------------------- ligação com o legado
-- `receitas` e `despesas` continuam existindo e sendo gravadas pelos fluxos
-- atuais; a coluna aponta para o lançamento espelho no razão, para não haver
-- saldo contado duas vezes quando a migração dos dados antigos rodar.
ALTER TABLE receitas ADD COLUMN id_lancamento INT NULL AFTER id_cobranca_avulsa;
ALTER TABLE despesas ADD COLUMN id_lancamento INT NULL AFTER criado_por;
