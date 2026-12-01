#!/usr/bin/env python3
"""
SAAS-01 — Assinatura do sistema (a academia paga pelo uso da plataforma).

  saas_config      uma linha só: academia cuja conta de recebimento gera os
                   links (a do PEVS, id 14), dia de vencimento (10) e com quantos
                   dias de antecedência o aviso aparece (5).
  saas_assinatura  por academia: valor mensal, ligada/desligada, início.
  saas_fatura      uma por academia e mês: vencimento, valor, status, link de
                   pagamento e baixa (automática pela InfinitePay ou manual).

"Atrasada" não é status gravado: é fatura pendente com vencimento passado.

Uso (na raiz do projeto):
  .venv/bin/python migrations/executar_saas_01_assinatura.py            # simulação
  .venv/bin/python migrations/executar_saas_01_assinatura.py --aplicar
  .venv/bin/python migrations/executar_saas_01_assinatura.py --reverter
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_connection  # noqa: E402

ACADEMIA_RECEBEDORA = 14   # Projeto Esportivo Semeando Vidas (PEVS)

DDL = [
    """CREATE TABLE IF NOT EXISTS saas_config (
         id TINYINT NOT NULL PRIMARY KEY,
         academia_recebedora_id INT NULL,
         dia_vencimento TINYINT NOT NULL DEFAULT 10,
         dias_aviso TINYINT NOT NULL DEFAULT 5,
         atualizado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
       ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS saas_assinatura (
         academia_id INT NOT NULL PRIMARY KEY,
         valor DECIMAL(10,2) NOT NULL DEFAULT 0,
         ativo TINYINT(1) NOT NULL DEFAULT 0,
         inicio DATE NULL,
         observacao VARCHAR(255) NULL,
         atualizado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
         CONSTRAINT fk_saas_assinatura_academia FOREIGN KEY (academia_id)
           REFERENCES academias (id) ON DELETE CASCADE
       ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS saas_fatura (
         id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
         academia_id INT NOT NULL,
         competencia DATE NOT NULL,
         vencimento DATE NOT NULL,
         valor DECIMAL(10,2) NOT NULL,
         status ENUM('pendente','pago','cancelado') NOT NULL DEFAULT 'pendente',
         link TEXT NULL,
         link_valor DECIMAL(10,2) NULL,
         link_gerado_em DATETIME NULL,
         pago_em DATETIME NULL,
         valor_pago DECIMAL(10,2) NULL,
         forma VARCHAR(30) NULL,
         baixado_por INT NULL,
         criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
         UNIQUE KEY uq_saas_fatura_mes (academia_id, competencia),
         KEY idx_saas_fatura_status (status, vencimento),
         CONSTRAINT fk_saas_fatura_academia FOREIGN KEY (academia_id)
           REFERENCES academias (id) ON DELETE CASCADE
       ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
]


def main():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if "--reverter" in sys.argv:
            for t in ("saas_fatura", "saas_assinatura", "saas_config"):
                cur.execute(f"DROP TABLE IF EXISTS {t}")
            conn.commit()
            print("✓ SAAS-01 revertida.")
            return
        cur.execute("SELECT nome FROM academias WHERE id = %s", (ACADEMIA_RECEBEDORA,))
        r = cur.fetchone()
        print(f"• conta recebedora: academia {ACADEMIA_RECEBEDORA} ({r[0] if r else 'NÃO ENCONTRADA'})")
        print("• tabelas: saas_config, saas_assinatura, saas_fatura")
        if "--aplicar" not in sys.argv:
            print("Simulação. Rode com --aplicar para gravar.")
            return
        for sql in DDL:
            cur.execute(sql)
        cur.execute(
            "INSERT IGNORE INTO saas_config (id, academia_recebedora_id, dia_vencimento, dias_aviso) "
            "VALUES (1, %s, 10, 5)", (ACADEMIA_RECEBEDORA,))
        conn.commit()
        print("✓ SAAS-01 aplicada.")
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
