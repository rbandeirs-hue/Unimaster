"""A checagem central de acesso na academia falha FECHADA.

`_exigir_acesso_na_academia` (app.py) restringe a equipe por área (financeiro,
acadêmico, gestão de usuários). Antes, qualquer exceção dentro dela terminava
em `return None` — acesso liberado. Agora a equipe restrita recebe 503;
login/logout seguem livres.

Só GET; nada grava.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_guard_falha_fechada.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                      # noqa: E402
from config import get_db_connection                     # noqa: E402
from utils import acesso_academia as acs                 # noqa: E402

_falhas = []


def checar(nome, condicao, detalhe=""):
    print(("  PASSOU  " if condicao else "  FALHOU  ") + nome
          + (f"  [{detalhe}]" if detalhe and not condicao else ""))
    if not condicao:
        _falhas.append(nome)


def _gestor_restrito():
    """Gestor de academia sem escopo amplo (não admin/associação/federação)."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""
            SELECT ru.usuario_id, ru.academia_id FROM roles_usuario ru
            JOIN roles r ON r.id = ru.role_id AND r.chave = 'gestor_academia'
            JOIN usuarios_academias ua ON ua.usuario_id = ru.usuario_id AND ua.academia_id = ru.academia_id
            WHERE ru.academia_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM roles_usuario r2 JOIN roles x ON x.id = r2.role_id
                              WHERE r2.usuario_id = ru.usuario_id
                                AND x.chave IN ('admin','gestor_associacao','gestor_federacao'))
            LIMIT 1""")
        return cur.fetchone()
    finally:
        conn.close()


def main():
    print("\nChecagem de acesso na academia falha fechada\n")
    g = _gestor_restrito()
    if not g:
        print("  PULADO   sem gestor de academia restrito")
        return
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(g["usuario_id"])
        s["modo_painel"] = "academia"
        s["academia_gerenciamento_id"] = g["academia_id"]
        s["_dominio_ok"] = g["academia_id"]

    r = c.get("/financeiro/painel/dashboard")
    checar("sem erro, a tela responde normalmente", r.status_code in (200, 302), r.status_code)

    orig = acs.acesso
    acs.acesso = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("simulado"))
    try:
        r = c.get("/financeiro/painel/dashboard")
        checar("com erro na checagem, bloqueia (503)", r.status_code == 503, r.status_code)
        r = c.get("/auth/logout")
        checar("logout segue livre", r.status_code in (200, 302), r.status_code)
    finally:
        acs.acesso = orig

    print()
    if _falhas:
        print(f"FALHARAM {len(_falhas)}: {', '.join(_falhas)}")
        sys.exit(1)
    print("Todos os cenários passaram.")


if __name__ == "__main__":
    main()
