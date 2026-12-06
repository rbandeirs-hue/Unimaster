"""Acesso externo da competição só com o token do evento.

/externo/<evento_id>/ é usado sem login na mesa da competição. Antes, bastava
visitar a URL (o id é sequencial) para a sessão ganhar acesso: apagar chaves,
criar lutas e inscrições, mexer no placar. Agora o link leva um token (HMAC do
id com o SECRET_KEY); sem ele, só a equipe logada entra. A API do placar segue
a mesma regra: aluno logado não opera placar.

Só faz GET e consulta a regra; não grava nada.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_externo_token.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                      # noqa: E402
from config import get_db_connection                     # noqa: E402
from blueprints.externo import routes as ext             # noqa: E402
from blueprints.eventos_competicoes import routes as ev  # noqa: E402

_falhas = []


def checar(nome, condicao, detalhe=""):
    print(("  PASSOU  " if condicao else "  FALHOU  ") + nome
          + (f"  [{detalhe}]" if detalhe and not condicao else ""))
    if not condicao:
        _falhas.append(nome)


def _dois_eventos():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM eventos_competicoes ORDER BY id DESC LIMIT 2")
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def main():
    print("\nAcesso externo da competição\n")
    eventos = _dois_eventos()
    if len(eventos) < 2:
        print("Sem eventos para testar.")
        return
    a, b = eventos
    with app.app_context():
        k_a = ext.token_externo(a)
        checar("token muda por evento", k_a != ext.token_externo(b))

    c = app.test_client()
    checar("sem token → 403", c.get(f"/externo/{a}/").status_code == 403)
    checar("token errado → 403", c.get(f"/externo/{a}/?k=000000").status_code == 403)
    checar("token de outro evento → 403",
           c.get(f"/externo/{b}/?k={k_a}").status_code == 403)
    checar("POST de chaves sem token → 403",
           c.post(f"/externo/{a}/chaves", data={}).status_code == 403)

    r = c.get(f"/externo/{a}/?k={k_a}")
    checar("token certo → 200", r.status_code == 200, r.status_code)
    checar("depois do token, outras telas do evento abrem",
           c.get(f"/externo/{a}/inscricoes").status_code == 200)
    checar("mas não as de outro evento", c.get(f"/externo/{b}/").status_code == 403)

    # Regra do placar (API resetar/atualizar).
    with app.test_request_context("/"):
        from flask import session
        checar("placar: anônimo sem token negado", not ev._placar_permitido_externo({"evento_id": a}))
        session["externo_evento_ok"] = a
        checar("placar: mesa com token do evento liberada", ev._placar_permitido_externo({"evento_id": a}))
        checar("placar: mesa de outro evento negada", not ev._placar_permitido_externo({"evento_id": b}))
        session.pop("externo_evento_ok")
        session["externo_evento_id"] = a  # chave antiga, de antes da trava
        checar("placar: sessão antiga não vale mais", not ev._placar_permitido_externo({"evento_id": a}))

    # Aluno logado não opera placar; equipe opera.
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""SELECT ru.usuario_id FROM roles_usuario ru JOIN roles r ON r.id = ru.role_id
                   WHERE r.chave = 'admin' LIMIT 1""")
    admin = cur.fetchone()
    conn.close()
    for modo, esperado in (("aluno", False), ("responsavel", False), ("admin", True)):
        c2 = app.test_client()
        with c2.session_transaction() as s:
            s["_user_id"] = str(admin[0])
            s["modo_painel"] = modo
        r = c2.get(f"/externo/{a}/")
        checar(f"logado em modo {modo}: {'entra' if esperado else 'barrado'}",
               (r.status_code == 200) == esperado, r.status_code)

    print()
    if _falhas:
        print(f"FALHARAM {len(_falhas)}: {', '.join(_falhas)}")
        sys.exit(1)
    print("Todos os cenários passaram.")


if __name__ == "__main__":
    main()
