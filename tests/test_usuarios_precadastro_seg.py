"""Usuários, pré-cadastro e associação: falhas de segurança corrigidas.

1. Gestor de academia não troca senha/CPF/papéis (nem inativa) quem está
   acima dele: papel global (admin, associação, federação) ou gestor de outra
   academia.
2. `?academia_id=` do pré-cadastro só vai para a sessão se for do usuário.
3. next/referrer só como caminho relativo do próprio site (open redirect).
4. /precadastro/verificar-email não existe mais (enumerava e-mails).

Nada é gravado: `mysql.connector.connect` é trocado por um espião que executa
só leitura (SELECT/SHOW) e anota as escritas sem executá-las.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_usuarios_precadastro_seg.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mysql.connector                                   # noqa: E402

_connect_real = mysql.connector.connect
ESCRITAS = []


class _CursorEspiao:
    """Executa leitura; escrita só é anotada."""

    def __init__(self, real):
        self._real = real
        self._pulou = False

    def execute(self, sql, params=None, *a, **k):
        cmd = sql.lstrip().lstrip("(").split(None, 1)[0].upper() if sql.strip() else ""
        if cmd in ("SELECT", "SHOW", "WITH", "DESCRIBE", "EXPLAIN"):
            self._pulou = False
            return self._real.execute(sql, params, *a, **k)
        ESCRITAS.append(" ".join(sql.split()))
        self._pulou = True
        return None

    def fetchone(self):
        return None if self._pulou else self._real.fetchone()

    def fetchall(self):
        return [] if self._pulou else self._real.fetchall()

    @property
    def rowcount(self):
        return 0 if self._pulou else self._real.rowcount

    @property
    def lastrowid(self):
        return None if self._pulou else self._real.lastrowid

    def __iter__(self):
        return iter(self.fetchall())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __getattr__(self, nome):
        return getattr(self._real, nome)


class _ConexaoEspia:
    def __init__(self, real):
        self._real = real

    def cursor(self, *a, **k):
        return _CursorEspiao(self._real.cursor(*a, **k))

    def commit(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __getattr__(self, nome):
        return getattr(self._real, nome)


def _connect_espiao(*a, **k):
    return _ConexaoEspia(_connect_real(*a, **k))


from app import app                                      # noqa: E402
from config import get_db_connection                     # noqa: E402
from blueprints.usuarios import routes as ur             # noqa: E402
from utils import acesso_academia as acs                 # noqa: E402

_falhas = []


def checar(nome, condicao, detalhe=""):
    print(("  PASSOU  " if condicao else "  FALHOU  ") + nome
          + (f"  [{detalhe}]" if detalhe and not condicao else ""))
    if not condicao:
        _falhas.append(nome)


def _um(sql, params=()):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(sql, params)
        return cur.fetchone()
    finally:
        conn.close()


class _Usuario:
    is_authenticated = True

    def __init__(self, uid, papeis=()):
        self.id = uid
        self.papeis = set(papeis)

    def has_role(self, r):
        return r in self.papeis


_SEM_GLOBAL = """NOT EXISTS (SELECT 1 FROM roles_usuario x JOIN roles y ON y.id = x.role_id
                 WHERE x.usuario_id = {u} AND y.chave IN ('admin','gestor_associacao','gestor_federacao'))"""


def _cpf_valido(base):
    d = [int(c) for c in f"{base:09d}"]
    for n in (10, 11):
        s = sum(v * p for v, p in zip(d, range(n, 1, -1)))
        r = (s * 10) % 11
        d.append(0 if r == 10 else r)
    return "".join(map(str, d))


def _login(cli, uid, academia_id, modo="academia"):
    with cli.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True
        s["modo_painel"] = modo
        s["academia_gerenciamento_id"] = academia_id
        s["finance_academia_id"] = academia_id


def main():
    print("\nUsuários / pré-cadastro / associação — segurança\n")

    # ------------------------------------------------------------ 3) redirect
    with app.test_request_context("/", base_url="https://sistema.exemplo"):
        d = ur._destino_seguro
        checar("next: caminho relativo passa", d("/alunos/?p=2", "X") == "/alunos/?p=2")
        checar("next: //host é recusado", d("//evil.com/x", "X") == "X")
        checar("next: /\\host é recusado", d("/\\evil.com", "X") == "X")
        checar("next: URL de outro host é recusada", d("https://evil.com/", "X") == "X")
        checar("next: javascript: é recusado", d("javascript:alert(1)", "X") == "X")
        checar("next: tab no meio é recusado", d("/\t/evil.com", "X") == "X")
        checar("next: URL absoluta do próprio host vira caminho",
               d("https://sistema.exemplo/painel/?a=1", "X") == "/painel/?a=1")
        checar("next: vazio usa o padrão", d(None, "X") == "X" and d("", "X") == "X")
    with app.test_request_context("/", base_url="https://sistema.exemplo",
                                  headers={"Referer": "https://evil.com/a"}):
        checar("referrer de outro host é ignorado", ur._referrer_seguro("/p") == "/p")
    with app.test_request_context("/", base_url="https://sistema.exemplo",
                                  headers={"Referer": "https://sistema.exemplo/alunos/?x=1"}):
        checar("referrer do próprio host vira caminho", ur._referrer_seguro("/p") == "/alunos/?x=1")

    # ------------------------------------------------------------ dados reais (leitura)
    # G: gestor principal numa academia só, sem papel global — de preferência
    # numa academia que tenha um alvo protegido vinculado (papel global ou
    # gestor também em outra academia).
    _g_sql = f"""SELECT ua.usuario_id AS id, ua.academia_id AS acad FROM usuarios_academias ua
               JOIN roles_usuario ru ON ru.usuario_id = ua.usuario_id AND ru.academia_id IN (0, ua.academia_id)
               JOIN roles r ON r.id = ru.role_id AND r.chave = 'gestor_academia'
               JOIN usuarios u ON u.id = ua.usuario_id AND COALESCE(u.ativo, 1) = 1
               WHERE ua.gestor_principal = 1 AND {_SEM_GLOBAL.format(u='ua.usuario_id')}
                 AND (SELECT COUNT(*) FROM usuarios_academias z WHERE z.usuario_id = ua.usuario_id) = 1
                 {{extra}}
               ORDER BY ua.usuario_id LIMIT 1"""
    _protegido_em = """EXISTS (SELECT 1 FROM usuarios_academias t
                        JOIN roles_usuario tr ON tr.usuario_id = t.usuario_id
                        JOIN roles trr ON trr.id = tr.role_id
                        WHERE t.academia_id = ua.academia_id AND t.usuario_id <> ua.usuario_id
                          AND (trr.chave IN ('admin','gestor_associacao','gestor_federacao')
                               OR (trr.chave = 'gestor_academia' AND tr.academia_id NOT IN (0, ua.academia_id))))"""
    g = _um(_g_sql.format(extra="AND " + _protegido_em)) or _um(_g_sql.format(extra=""))
    A = g["acad"]
    # T1: vinculado a A e protegido.
    t_multi = _um("""SELECT t.usuario_id AS id FROM usuarios_academias t
                     JOIN roles_usuario tr ON tr.usuario_id = t.usuario_id
                     JOIN roles trr ON trr.id = tr.role_id
                     WHERE t.academia_id = %s AND t.usuario_id <> %s
                       AND (trr.chave IN ('admin','gestor_associacao','gestor_federacao')
                            OR (trr.chave = 'gestor_academia' AND tr.academia_id NOT IN (0, %s)))
                     LIMIT 1""", (A, g["id"], A))
    # T2: aluno comum de A (sem papel de gestão em lugar nenhum).
    t_aluno = _um("""SELECT ua.usuario_id AS id, u.cpf FROM usuarios_academias ua
                     JOIN usuarios u ON u.id = ua.usuario_id
                     WHERE ua.academia_id = %s AND ua.usuario_id <> %s
                       AND NOT EXISTS (SELECT 1 FROM roles_usuario x JOIN roles y ON y.id = x.role_id
                                       WHERE x.usuario_id = ua.usuario_id
                                         AND y.chave NOT IN ('aluno','responsavel','visitante'))
                     LIMIT 1""", (A, g["id"]))
    # Alguém com papel global (qualquer um).
    t_global = _um("""SELECT ru.usuario_id AS id FROM roles_usuario ru JOIN roles r ON r.id = ru.role_id
                      WHERE r.chave IN ('admin','gestor_associacao') ORDER BY r.chave = 'admin' DESC LIMIT 1""")
    t_admin = _um("""SELECT ru.usuario_id AS id FROM roles_usuario ru JOIN roles r ON r.id = ru.role_id
                     WHERE r.chave = 'admin' LIMIT 1""")

    # ------------------------------------------------------------ 1) _alvo_protegido
    orig_cu, orig_u = ur.current_user, acs._usuario
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        with app.test_request_context("/"):
            gest = _Usuario(g["id"], {"gestor_academia"})
            ur.current_user = gest
            acs._usuario = lambda: gest
            if t_multi:
                checar("gestor: alvo protegido vinculado à academia dele",
                       ur._alvo_protegido(cur, t_multi["id"]) is True)
            checar("gestor: alvo com papel global é protegido", ur._alvo_protegido(cur, t_global["id"]) is True)
            if not t_multi:
                print("  PULADO   sem alvo protegido vinculado à academia do gestor")
            if t_aluno:
                checar("gestor: aluno da própria academia não é protegido",
                       ur._alvo_protegido(cur, t_aluno["id"]) is False)
            checar("gestor: ele mesmo não é protegido", ur._alvo_protegido(cur, g["id"]) is False)

            assoc = _Usuario(-1, {"gestor_associacao"})
            ur.current_user = assoc
            acs._usuario = lambda: assoc
            checar("associação: admin é protegido", ur._alvo_protegido(cur, t_admin["id"]) is True)
            checar("associação: gestor de academia não é protegido", ur._alvo_protegido(cur, g["id"]) is False)
            cur.execute("""SELECT ru.usuario_id AS id, u.id_associacao FROM roles_usuario ru
                           JOIN roles r ON r.id = ru.role_id JOIN usuarios u ON u.id = ru.usuario_id
                           WHERE r.chave = 'gestor_federacao' LIMIT 1""")
            t_fed = cur.fetchone()
            if t_fed:
                checar("associação: gestor de federação é protegido",
                       ur._alvo_protegido(cur, t_fed["id"]) is True)
            cur.execute("""SELECT ru.usuario_id AS id, u.id_associacao FROM roles_usuario ru
                           JOIN roles r ON r.id = ru.role_id JOIN usuarios u ON u.id = ru.usuario_id
                           WHERE r.chave = 'gestor_associacao' AND u.id_associacao IS NOT NULL
                             AND NOT EXISTS (SELECT 1 FROM roles_usuario x JOIN roles y ON y.id = x.role_id
                                             WHERE x.usuario_id = ru.usuario_id
                                               AND y.chave IN ('admin', 'gestor_federacao'))
                           LIMIT 1""")
            t_ass = cur.fetchone()
            if t_ass:
                assoc.id_associacao = t_ass["id_associacao"]
                checar("associação: colega da mesma associação não é protegido",
                       ur._alvo_protegido(cur, t_ass["id"]) is False)
                assoc.id_associacao = -999
                checar("associação: gestor de outra associação é protegido",
                       ur._alvo_protegido(cur, t_ass["id"]) is True)
            else:
                print("  PULADO   sem gestor de associação para testar")

            adm = _Usuario(-1, {"admin"})
            ur.current_user = adm
            acs._usuario = lambda: adm
            checar("admin: nunca limitado", ur._alvo_protegido(cur, t_admin["id"]) is False
                   and ur._alvo_protegido(cur, t_global["id"]) is False)
    finally:
        ur.current_user, acs._usuario = orig_cu, orig_u
        conn.close()

    # ------------------------------------------------------------ fluxo HTTP com espião
    app.config["WTF_CSRF_ENABLED"] = False
    mysql.connector.connect = _connect_espiao
    try:
        cli = app.test_client()
        _login(cli, g["id"], A)

        if t_multi:
            alvo = t_multi["id"]
        else:
            alvo = t_global["id"]
        ESCRITAS.clear()
        r = cli.post(f"/usuarios/editar/{alvo}",
                     data={"senha": "Tomada#123", "cpf": _cpf_valido(123456780), "roles": [],
                           "next": "//evil.com/x"})
        cred = [s for s in ESCRITAS if s.startswith("UPDATE usuarios SET senha")
                or s.startswith("UPDATE usuarios SET cpf") or "roles_usuario" in s]
        checar("editar: gestor não troca senha/CPF/papéis de alvo protegido", not cred, str(cred))
        checar("editar: next //evil.com não vira destino",
               "evil.com" not in (r.headers.get("Location") or ""), r.headers.get("Location"))
        if t_multi:
            checar("editar: o POST chegou a ser processado (não barrado antes)",
                   (r.headers.get("Location") or "").endswith("/usuarios/lista"), r.headers.get("Location"))

        ESCRITAS.clear()
        r = cli.post(f"/usuarios/{alvo}/toggle-ativo")
        checar("toggle-ativo: alvo protegido dá 403 sem gravar",
               r.status_code == 403 and not any("SET ativo" in s for s in ESCRITAS), f"{r.status_code} {ESCRITAS}")

        if t_aluno:
            ESCRITAS.clear()
            r = cli.post(f"/usuarios/editar/{t_aluno['id']}",
                         data={"senha": "Nova#123", "cpf": t_aluno.get("cpf") or "",
                               "next": "/usuarios/lista?page=2"})
            checar("editar: gestor ainda troca senha de aluno da academia",
                   any(s.startswith("UPDATE usuarios SET senha") for s in ESCRITAS), str(ESCRITAS[:5]))
            checar("editar: next relativo é respeitado",
                   (r.headers.get("Location") or "").endswith("/usuarios/lista?page=2"), r.headers.get("Location"))

        # Sem permissão + Referer externo: volta para dentro do site.
        r = cli.get(f"/usuarios/editar/{t_admin['id']}", headers={"Referer": "https://evil.com/a"})
        checar("editar sem permissão: referrer externo ignorado",
               r.status_code in (301, 302) and "evil.com" not in (r.headers.get("Location") or ""),
               f"{r.status_code} {r.headers.get('Location')}")

        # ---------------------------------------------------------- 2) sessão do pré-cadastro
        from blueprints.precadastro import routes as pr
        orig_ids = pr._get_academias_ids
        pr._get_academias_ids = lambda: [A, -77]
        try:
            for valor, esperado in ((999999, A), ("x", A), (-77, -77)):
                with app.test_request_context(f"/precadastro/?academia_id={valor}"):
                    from flask import session as _s
                    _s["academia_gerenciamento_id"] = A
                    pr._get_academia_filtro()
                    checar(f"_get_academia_filtro: academia_id={valor} -> sessão {esperado}",
                           _s.get("academia_gerenciamento_id") == esperado, str(_s.get("academia_gerenciamento_id")))
        finally:
            pr._get_academias_ids = orig_ids
        g2 = _um(f"""SELECT ua.usuario_id AS id, MIN(ua.academia_id) AS a1, MAX(ua.academia_id) AS a2
                    FROM usuarios_academias ua
                    JOIN roles_usuario ru ON ru.usuario_id = ua.usuario_id AND ru.academia_id IN (0, ua.academia_id)
                    JOIN roles r ON r.id = ru.role_id AND r.chave = 'gestor_academia'
                    JOIN usuarios u ON u.id = ua.usuario_id AND COALESCE(u.ativo, 1) = 1
                    WHERE {_SEM_GLOBAL.format(u='ua.usuario_id')}
                    GROUP BY ua.usuario_id HAVING COUNT(DISTINCT ua.academia_id) >= 2 LIMIT 1""")
        if g2:
            estranha = _um("""SELECT id FROM academias WHERE id NOT IN
                              (SELECT academia_id FROM usuarios_academias WHERE usuario_id = %s) LIMIT 1""",
                           (g2["id"],))["id"]
            cli2 = app.test_client()
            _login(cli2, g2["id"], g2["a1"])
            cli2.get(f"/precadastro/?academia_id={estranha}")
            with cli2.session_transaction() as s:
                checar("pré-cadastro: academia alheia na URL não entra na sessão",
                       s.get("academia_gerenciamento_id") == g2["a1"]
                       and s.get("finance_academia_id") == g2["a1"],
                       str(s.get("academia_gerenciamento_id")))
            cli2.get("/precadastro/?academia_id=abc")
            with cli2.session_transaction() as s:
                checar("pré-cadastro: academia_id não numérico não quebra nem grava",
                       s.get("academia_gerenciamento_id") == g2["a1"])
            # (Trocar para a outra academia própria pela URL não vale aqui: o
            # app.py trava a academia escolhida e reescreve o ?academia_id=.)
        else:
            print("  PULADO   sem gestor com duas academias")

        # ---------------------------------------------------------- 4) verificar-email
        # A rota foi removida (respondia se um e-mail existe; ninguém a usava).
        r = app.test_client().post("/precadastro/verificar-email", json={"email": "x@y.com"})
        checar("verificar-email: rota removida", r.status_code in (404, 405), f"{r.status_code}")
    finally:
        mysql.connector.connect = _connect_real

    print()
    if _falhas:
        print(f"FALHARAM {len(_falhas)}: {', '.join(_falhas)}")
        sys.exit(1)
    print("Todos os cenários passaram.")


if __name__ == "__main__":
    main()
