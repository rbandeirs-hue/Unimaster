#!/usr/bin/env python3
"""
SAAS-02 — Cobrança do sistema configurável por academia.

  saas_assinatura.dia_vencimento          NULL = usa o padrão de saas_config
  saas_assinatura.dias_aviso              NULL = usa o padrão
  saas_assinatura.academia_recebedora_id  NULL = usa a conta padrão
  saas_assinatura.gateway                 meio de pagamento (asaas, cora, infinitepay,
                                          mercadopago, efi, sumup) entre os que a conta
                                          recebedora tem; NULL = o ativo dela
  saas_fatura.recebedora_id / gateway /   conta e meio em que a cobrança FOI gerada —
    payment_id / pix_copia_cola           são eles que confirmam o pagamento, mesmo
                                          que a configuração mude depois.
  saas_fatura.comprovante_*               PIX pago por fora: o gestor envia o
                                          comprovante e o admin confirma a baixa.

Uso:
  .venv/bin/python migrations/executar_saas_02_config_por_academia.py [--aplicar|--reverter]
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_connection  # noqa: E402

COLS = {
    "saas_assinatura": [("dia_vencimento", "TINYINT NULL"), ("dias_aviso", "TINYINT NULL"),
                        ("academia_recebedora_id", "INT NULL"), ("gateway", "VARCHAR(20) NULL")],
    "saas_fatura": [("recebedora_id", "INT NULL"), ("gateway", "VARCHAR(20) NULL"),
                    ("payment_id", "VARCHAR(120) NULL"), ("pix_copia_cola", "TEXT NULL"),
                    ("comprovante_url", "VARCHAR(255) NULL"), ("comprovante_em", "DATETIME NULL"),
                    ("comprovante_obs", "VARCHAR(255) NULL")],
}


def main():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        for tabela, cols in COLS.items():
            cur.execute(f"SHOW COLUMNS FROM {tabela}")
            existentes = {r[0] for r in cur.fetchall()}
            for nome, tipo in cols:
                if "--reverter" in sys.argv:
                    if nome in existentes:
                        cur.execute(f"ALTER TABLE {tabela} DROP COLUMN {nome}")
                elif nome not in existentes:
                    print(f"• {tabela}.{nome}")
                    if "--aplicar" in sys.argv:
                        cur.execute(f"ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}")
        conn.commit()
        print("✓ feito." if ("--aplicar" in sys.argv or "--reverter" in sys.argv)
              else "Simulação. Rode com --aplicar para gravar.")
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
