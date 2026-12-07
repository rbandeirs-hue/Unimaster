#!/usr/bin/env python3
"""
USU-01 — usuarios.ultimo_acesso (DATETIME NULL, com índice).

Gravado pelo app (utils/ultimo_acesso.py) a cada página aberta, no máximo uma
vez a cada 5 minutos por sessão. NULL = não acessou desde que o registro
começou (07/12/2026).

Uso (na raiz do projeto):
  .venv/bin/python migrations/executar_usu_01_ultimo_acesso.py            # simulação
  .venv/bin/python migrations/executar_usu_01_ultimo_acesso.py --aplicar
  .venv/bin/python migrations/executar_usu_01_ultimo_acesso.py --reverter
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_connection  # noqa: E402


def main():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SHOW COLUMNS FROM usuarios LIKE 'ultimo_acesso'")
        existe = cur.fetchone() is not None
        if "--reverter" in sys.argv:
            if existe:
                cur.execute("ALTER TABLE usuarios DROP INDEX idx_usuarios_ultimo_acesso, DROP COLUMN ultimo_acesso")
                conn.commit()
            print("✓ USU-01 revertida.")
            return
        print("• usuarios.ultimo_acesso:", "já existe" if existe else "será criada")
        if "--aplicar" not in sys.argv or existe:
            print("Simulação. Rode com --aplicar para gravar." if not existe else "Nada a fazer.")
            return
        cur.execute("ALTER TABLE usuarios ADD COLUMN ultimo_acesso DATETIME NULL, "
                    "ADD INDEX idx_usuarios_ultimo_acesso (ultimo_acesso)")
        conn.commit()
        print("✓ USU-01 aplicada.")
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
