"""Login e "esqueci a senha": o atacante não escolhe o link nem zera o contador.

1. O link de redefinição era montado com request.url_root, ou seja, com o
   cabeçalho Host da requisição: um POST com `Host: evil.com` fazia a vítima
   receber o token apontando para o site do atacante.
2. O contador de tentativas de login ficava no cookie de sessão; descartá-lo a
   cada tentativa dava tentativas ilimitadas. Agora há também contagem no
   servidor (tabela limite_tentativas, migration sec_01), por IP e por conta.

O e-mail é trocado por um espião; o usuário é temporário e apagado no fim.
Se a migration sec_01 ainda não rodou, os cenários do item 2 são pulados.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_auth_limites.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from werkzeug.security import generate_password_hash     # noqa: E402

from app import app                                      # noqa: E402
from config import get_db_connection                     # noqa: E402
from blueprints.auth import routes as auth               # noqa: E402

EMAIL = "sec01-teste@exemplo.invalid"
IP = "203.0.113.77"          # faixa de documentação: não colide com ninguém
_falhas = []


def checar(nome, condicao, detalhe=""):
    print(("  PASSOU  " if condicao else "  FALHOU  ") + nome
          + (f"  [{detalhe}]" if detalhe and not condicao else ""))
    if not condicao:
        _falhas.append(nome)


def _sql(sql, params=(), buscar=False):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        if buscar:
            return cur.fetchall()
        conn.commit()
    finally:
        conn.close()


def limpar():
    ids = _sql("SELECT id FROM usuarios WHERE email=%s", (EMAIL,), buscar=True)
    for (uid,) in ids:
        _sql("DELETE FROM password_reset_tokens WHERE usuario_id=%s", (uid,))
        _sql("DELETE FROM usuarios WHERE id=%s", (uid,))
    try:
        _sql("DELETE FROM limite_tentativas WHERE chave LIKE %s OR chave LIKE %s OR chave LIKE %s",
             (f"%{IP}%", f"%{EMAIL}%", "%sec01-inexistente%"))
    except Exception:
        pass


def _tem_tabela():
    try:
        _sql("SELECT 1 FROM limite_tentativas LIMIT 1", buscar=True)
        return True
    except Exception:
        return False


def main():
    app.config["WTF_CSRF_ENABLED"] = False
    limpar()
    _sql("INSERT INTO usuarios (nome, email, senha, ativo) VALUES (%s, %s, %s, 1)",
         ("Teste SEC-01", EMAIL, generate_password_hash("senha-certa-123")))
    try:
        print("\nLink de redefinição não segue o Host\n")
        enviados = []
        orig = auth.enviar_email_redefinicao_senha
        auth.enviar_email_redefinicao_senha = lambda **kw: enviados.append(kw) or True
        try:
            c = app.test_client()
            c.post("/auth/esqueci-senha", data={"email": EMAIL},
                   headers={"Host": "evil.example.com"},
                   environ_base={"REMOTE_ADDR": IP})
        finally:
            auth.enviar_email_redefinicao_senha = orig
        base = enviados[0]["base_url"] if enviados else ""
        checar("e-mail foi montado", bool(enviados))
        checar("link não usa o Host do atacante", "evil" not in base, base)
        checar("link usa o endereço oficial", base.startswith("https://"), base)

        print("\nContador de login no servidor\n")
        if not _tem_tabela():
            print("  PULADO   migration sec_01 não aplicada (tabela limite_tentativas)")
        else:
            # Cada tentativa num cliente novo = cookie descartado.
            for _ in range(auth._MAX_TENTATIVAS):
                app.test_client().post("/auth/login", data={"cpf": EMAIL, "senha": "errada"},
                                       environ_base={"REMOTE_ADDR": IP})
            r = app.test_client().post("/auth/login", data={"cpf": EMAIL, "senha": "senha-certa-123"},
                                       environ_base={"REMOTE_ADDR": "203.0.113.78"})
            html = r.get_data(as_text=True)
            checar("conta bloqueada mesmo com cookie novo e outro IP",
                   "Muitas tentativas" in html, r.status_code)

            for i in range(auth._MAX_POR_IP):
                app.test_client().post("/auth/login",
                                       data={"cpf": f"sec01-inexistente-{i}@x.invalid", "senha": "x"},
                                       environ_base={"REMOTE_ADDR": IP})
            r = app.test_client().post("/auth/login", data={"cpf": "outra@x.invalid", "senha": "x"},
                                       environ_base={"REMOTE_ADDR": IP})
            checar("IP bloqueado depois de muitas contas diferentes",
                   "Muitas tentativas" in r.get_data(as_text=True))
    finally:
        limpar()

    print()
    if _falhas:
        print(f"FALHARAM {len(_falhas)}: {', '.join(_falhas)}")
        sys.exit(1)
    print("Todos os cenários passaram.")


if __name__ == "__main__":
    main()
