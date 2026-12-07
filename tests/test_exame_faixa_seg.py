"""Exame de faixa: isolamento entre academias e entre associações.

Cenários que existiam:
  * _escopo usava a cópia antiga das academias do usuário (a de eventos), que
    devolve todas as academias vinculadas, sem o papel por academia (MM-14) e
    sem a trava da academia escolhida na entrada. Com ?academia_id=B na URL, o
    gestor logado na academia A abria a lista de aptos, a banca, as fichas e
    liberava/marcava alunos da academia B.
  * /exame-faixa/evento/<id>/inscrever só conferia o dono quando o exame era de
    uma academia. Exame da associação (sem dono) abria para qualquer aluno pelo
    id: a rota aderia a academia dele ao exame de outra associação (gravando em
    eventos_competicoes_adesao) e inscrevia com a tabela de preços alheia.

Nada é gravado: a conexão das rotas troca commit por rollback e as funções que
gravam (adesão, inscrição + fatura) são trocadas por espiões.

Uso:  FLASK_ENV=production PYTHONPATH=. .venv/bin/python tests/test_exame_faixa_seg.py
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                   # noqa: E402
from tests._espelho import espelhar  # noqa: E402
from config import get_db_connection                  # noqa: E402
from blueprints.exame_faixa import routes as exr      # noqa: E402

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


class _ConexaoSemGravar:
    """Conexão que nunca grava: commit vira rollback."""

    def __init__(self, conn):
        self._conn = conn

    def commit(self):
        self._conn.rollback()

    def close(self):
        try:
            self._conn.rollback()
        finally:
            self._conn.close()

    def __getattr__(self, nome):
        return getattr(self._conn, nome)


def _cliente(usuario_id, modo, **sessao):
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(usuario_id)
        s["_fresh"] = True
        s["modo_painel"] = modo
        s.update(sessao)
    return c


def _flashes(c):
    with c.session_transaction() as s:
        msgs = [m for _, m in s.get("_flashes", [])]
        s.pop("_flashes", None)
    return " | ".join(msgs)


class _Espioes:
    """Troca, no módulo das rotas, conexão, render e funções que gravam."""

    def __init__(self):
        self.render = []
        self.adesoes = []
        self.inscricoes = []
        self._orig = {}

    def __enter__(self):
        for nome in ("get_db_connection", "render_template", "_garantir_adesao", "_criar_inscricao"):
            self._orig[nome] = getattr(exr, nome)
        orig_conn = self._orig["get_db_connection"]
        espelhar(exr, "get_db_connection", lambda: _ConexaoSemGravar(orig_conn()))

        def render(tpl, **ctx):
            self.render.append((tpl, ctx))
            return "ok"

        espelhar(exr, "render_template", render)
        espelhar(exr, "_garantir_adesao", lambda cur, ev_id, ac_id: self.adesoes.append((ev_id, ac_id)))

        def criar(cur, ev, aluno, sit, extra=None):
            self.inscricoes.append(aluno["id"])
            return 0, None

        espelhar(exr, "_criar_inscricao", criar)
        return self

    def __exit__(self, *exc):
        for nome, f in self._orig.items():
            espelhar(exr, nome, f)


# ---------------------------------------------------------------- escopo
def testar_escopo_regra():
    """_escopo segue utils/academias_usuario.academias_ids (espião no lugar)."""
    print("\nEscopo de gestão: regra única das academias\n")

    class _U:
        is_authenticated = True
        id = -1
        id_academia = id_associacao = id_federacao = None

        def __init__(self, *p):
            self.p = set(p)

        def has_role(self, r):
            return r in self.p

    acs = _um("""SELECT a1.id AS a, a2.id AS b FROM academias a1 JOIN academias a2
                 ON a2.id <> a1.id ORDER BY a1.id, a2.id LIMIT 1""")
    orig_user, orig_ids = exr.current_user, getattr(exr, "academias_ids", None)
    chamadas = []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        def espiao(*a, **kw):
            chamadas.append(1)
            return [acs["a"]]

        espelhar(exr, "academias_ids", espiao)
        espelhar(exr, "current_user", _U("gestor_academia"))
        with app.test_request_context(f"/exame-faixa/alunos?academia_id={acs['b']}"):
            from flask import session
            session["modo_painel"] = "academia"
            try:
                esc = exr._escopo(cur)
            except Exception as e:   # regra antiga lê o usuário real do flask_login
                print(f"  (_escopo falhou: {e!r})")
                esc = None
        checar("regra: _escopo consulta academias_ids()", bool(chamadas))
        checar("regra: academia_id da URL fora do escopo é ignorado",
               esc and esc["academia_id"] == acs["a"], esc and esc["academia_id"])
        checar("regra: academias do escopo são só as da regra única",
               esc and [a["id"] for a in esc["academias"]] == [acs["a"]],
               esc and [a["id"] for a in esc["academias"]])
    finally:
        espelhar(exr, "current_user", orig_user)
        if orig_ids is None:
            del exr.academias_ids
        else:
            espelhar(exr, "academias_ids", orig_ids)
        conn.close()


def testar_escopo_academia_escolhida():
    """Gestor de duas academias, logado numa: ?academia_id= da outra não abre."""
    print("\nEscopo de gestão: academia escolhida na entrada\n")
    g = _um("""SELECT u.id, MIN(ua.academia_id) AS a, MAX(ua.academia_id) AS b
               FROM usuarios u
               JOIN usuarios_academias ua ON ua.usuario_id = u.id
               JOIN roles_usuario ru ON ru.usuario_id = u.id
               JOIN roles r ON r.id = ru.role_id
               GROUP BY u.id
               HAVING COUNT(DISTINCT ua.academia_id) >= 2
                  AND SUM(r.chave = 'gestor_academia') > 0
                  AND SUM(r.chave IN ('admin', 'gestor_associacao', 'gestor_federacao')) = 0
               ORDER BY u.id LIMIT 1""")
    if not g:
        print("  (sem gestor com duas academias para testar)")
        return
    escolhida, outra = g["b"], g["a"]
    with _Espioes() as esp:
        c = _cliente(g["id"], "academia", academia_gerenciamento_id=escolhida)
        # GET com ?academia_id= divergente o app.py já reescreve; sem o
        # parâmetro, a cópia antiga caía na primeira academia vinculada (a
        # outra) e os POSTs (academia_id no form) não passam por aquela trava.
        r = c.get("/exame-faixa/alunos")
        esc = next((ctx.get("esc") for tpl, ctx in esp.render if ctx.get("esc")), None)
        checar("lista de aptos fica na academia escolhida",
               r.status_code == 200 and esc and esc["academia_id"] == escolhida,
               f"{r.status_code} {esc and esc['academia_id']}")
        checar("a outra academia não aparece no seletor",
               esc and outra not in [a["id"] for a in esc["academias"]],
               esc and [a["id"] for a in esc["academias"]])
        # Escrita: liberar aluno que só é da outra academia. Sem motivo, de modo
        # que nem a versão vulnerável grava (ela parava em "Informe o motivo").
        aluno_b = _um("""SELECT a.id FROM alunos a WHERE a.id_academia = %s
                         AND NOT EXISTS (SELECT 1 FROM alunos_academias aa
                                         WHERE aa.aluno_id = a.id AND aa.academia_id = %s)
                         ORDER BY a.id LIMIT 1""", (outra, escolhida))
        if aluno_b:
            _flashes(c)
            r = c.post(f"/exame-faixa/aluno/{aluno_b['id']}/liberar",
                       data={"academia_id": outra})
            checar("liberar aluno da outra academia é negado",
                   r.status_code == 302 and "Aluno não encontrado" in _flashes(c), r.status_code)
            r = c.get(f"/exame-faixa/aluno/{aluno_b['id']}/historico")
            checar("histórico de aluno da outra academia é negado",
                   r.status_code == 302 and "Aluno não encontrado" in _flashes(c), r.status_code)


# ------------------------------------------------------------- inscrição
def testar_inscrever():
    print("\nInscrição do aluno no exame (evento de outra associação)\n")
    alvo = _um("""SELECT u.id, a.id AS aluno_id, a.id_academia, ac.id_associacao,
                         (SELECT b.id FROM alunos b WHERE b.id_academia = a.id_academia
                            AND b.id <> a.id AND (b.usuario_id IS NULL OR b.usuario_id <> u.id)
                          ORDER BY b.id LIMIT 1) AS colega_id
                  FROM usuarios u
                  JOIN alunos a ON a.usuario_id = u.id
                  JOIN academias ac ON ac.id = a.id_academia AND ac.id_associacao IS NOT NULL
                  WHERE NOT EXISTS (SELECT 1 FROM roles_usuario ru JOIN roles r ON r.id = ru.role_id
                                    WHERE ru.usuario_id = u.id AND r.chave <> 'aluno')
                    AND (SELECT COUNT(*) FROM alunos x WHERE x.usuario_id = u.id) = 1
                  HAVING colega_id IS NOT NULL
                  ORDER BY u.id LIMIT 1""")
    if not alvo:
        print("  (sem aluno com colega para testar)")
        return
    agora = datetime.now()

    def evento(id_assoc, dono=None):
        # id 0: nenhuma inscrição real casa com ele.
        return {"id": 0, "nome": "Exame (teste)", "id_associacao": id_assoc,
                "exame_academia_id": dono, "status": "ativo", "exame_faixa": 1,
                "data_inicio": agora - timedelta(days=1), "data_fim": agora + timedelta(days=5),
                "exame_data_prova": agora + timedelta(days=6), "exame_prazo_pagamento": None,
                "exame_gera_fatura": 1}

    orig_evento = exr._evento
    try:
        with _Espioes() as esp:
            # Modo academia: no modo aluno, a cobrança de cadastro completo
            # (app.py) desvia antes da rota quando o cadastro está pendente.
            c = _cliente(alvo["id"], "academia")
            url = "/exame-faixa/evento/0/inscrever"

            espelhar(exr, "_evento", lambda cur, eid: evento(-12345))
            r = c.get(url)
            checar("exame de outra associação não abre para o aluno",
                   r.status_code == 302 and "outra associação" in _flashes(c), r.status_code)
            checar("academia do aluno não adere ao exame alheio", not esp.adesoes, esp.adesoes)
            r = c.post(url, data={"telefone": "0"})
            checar("aluno não se inscreve no exame de outra associação",
                   r.status_code == 302 and not esp.inscricoes and "outra associação" in _flashes(c),
                   f"{r.status_code} {esp.inscricoes}")

            # Exame de outra academia (regra que já existia).
            outra = _um("SELECT id FROM academias WHERE id <> %s ORDER BY id LIMIT 1",
                        (alvo["id_academia"],))
            espelhar(exr, "_evento", lambda cur, eid: evento(alvo["id_associacao"], dono=outra["id"]))
            r = c.get(url)
            checar("exame de outra academia não abre",
                   r.status_code == 302 and "outra academia" in _flashes(c), r.status_code)

            # Exame da própria associação continua abrindo — e só com o próprio
            # cadastro, mesmo pedindo o aluno_id de um colega.
            espelhar(exr, "_evento", lambda cur, eid: evento(alvo["id_associacao"]))
            esp.render.clear()
            r = c.get(f"{url}?aluno_id={alvo['colega_id']}")
            fl = _flashes(c)
            ctx = next((x for tpl, x in esp.render if tpl == "exame_faixa/inscrever.html"), None)
            checar("exame da própria associação abre", r.status_code == 200 and ctx is not None,
                   f"{r.status_code} {fl}")
            checar("aluno_id de colega na URL cai no próprio cadastro",
                   ctx is not None and ctx["aluno"]["id"] == alvo["aluno_id"],
                   ctx and ctx["aluno"]["id"])
    finally:
        espelhar(exr, "_evento", orig_evento)


def main():
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["TESTING"] = True
    testar_escopo_regra()
    testar_escopo_academia_escolhida()
    testar_inscrever()
    print()
    if _falhas:
        print(f"{len(_falhas)} falha(s): {', '.join(_falhas)}")
        sys.exit(1)
    print("Tudo certo.")


if __name__ == "__main__":
    main()
