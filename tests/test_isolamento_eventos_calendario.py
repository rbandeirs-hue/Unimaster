"""Inscrições de eventos e calendário: uma academia não mexe no que é de outra.

Cenários que existiam:
  * /eventos-competicoes/<id>/inscritos?academia_id=B mostrava a qualquer logado
    os dados pessoais (dados_form) e o token público de inscrição da academia B;
    cancelar-inscricao, locais-inscricao e gerar-link-inscricao aceitavam o
    academia_id do form sem conferir.
  * No calendário, o aluno (que cai no nível da academia dele) criava, cancelava
    e aprovava eventos; /calendario/visualizar?nivel=&nivel_id= abria o
    calendário de qualquer academia/associação.

Usa usuários reais só para leitura (test_client). Os POSTs vão com ids que não
existem (0), de modo que mesmo sem a trava nada seria gravado; o que distingue
é a mensagem "Acesso negado"/"Permissão negada".

Uso:  PYTHONPATH=. .venv/bin/python tests/test_isolamento_eventos_calendario.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                      # noqa: E402
from config import get_db_connection                     # noqa: E402
from blueprints.calendario import routes as cal          # noqa: E402
from blueprints.eventos_competicoes import routes as ev  # noqa: E402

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


# Usuário só com papel de aluno, com cadastro de aluno numa academia.
SQL_ALUNO = """
    SELECT u.id, a.id AS aluno_id, a.id_academia
    FROM usuarios u
    JOIN alunos a ON a.usuario_id = u.id
    JOIN roles_usuario ru ON ru.usuario_id = u.id
    JOIN roles r ON r.id = ru.role_id
    WHERE a.id_academia IS NOT NULL
    GROUP BY u.id
    HAVING SUM(LOWER(r.nome) <> 'aluno') = 0
    ORDER BY u.id LIMIT 1"""

# Gestor de academia (sem admin/gestor de associação/federação) e a academia dele.
SQL_GESTOR = """
    SELECT u.id, MIN(ua.academia_id) AS academia_id
    FROM usuarios u
    JOIN usuarios_academias ua ON ua.usuario_id = u.id
    JOIN roles_usuario ru ON ru.usuario_id = u.id
    JOIN roles r ON r.id = ru.role_id
    GROUP BY u.id
    HAVING SUM(LOWER(r.nome) IN ('gestor academia', 'gestor_academia')) > 0
       AND SUM(LOWER(r.nome) IN ('administrador', 'admin', 'gestor associação',
               'gestor associacao', 'gestor_associacao', 'gestor federação',
               'gestor federacao', 'gestor_federacao')) = 0
       AND COUNT(DISTINCT ua.academia_id) = 1
       AND MIN(ua.academia_id) <> %s
    ORDER BY u.id LIMIT 1"""


def _cliente(usuario_id, modo):
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(usuario_id)
        s["_fresh"] = True
        s["modo_painel"] = modo
    return c


def _flashes(c):
    with c.session_transaction() as s:
        msgs = [m for _, m in s.get("_flashes", [])]
        s.pop("_flashes", None)
    return " | ".join(msgs)


def testar_inscricoes(aluno, gestor, alvo):
    print("\nInscrições de eventos (academia_id da URL/form)\n")
    if not alvo:
        print("  (sem adesão de outra academia para testar)")
        return
    ev_id, acad_b = alvo["evento_id"], alvo["academia_id"]
    url = f"/eventos-competicoes/{ev_id}/inscritos?academia_id={acad_b}"

    # (No modo aluno o painel já desvia antes da rota; o pior caso é o aluno
    # com a sessão no modo academia, que cai no fallback de id_academia.)
    for quem, uid, modo in (("aluno em modo academia", aluno["id"], "academia"),
                            ("gestor de outra academia", gestor["id"], "academia")):
        c = _cliente(uid, modo)
        r = c.get(url)
        checar(f"inscritos da academia B negado ao {quem}",
               r.status_code == 302 and "Acesso negado" in _flashes(c), r.status_code)
        for rota, campo in (("cancelar-inscricao/0", "cancelar"),
                            ("locais-inscricao", "locais"),
                            ("gerar-link-inscricao", "link")):
            r = c.post(f"/eventos-competicoes/0/{rota}", data={"academia_id": acad_b})
            checar(f"{campo} da academia B negado ao {quem}",
                   r.status_code == 302 and "Acesso negado" in _flashes(c))

    # Quem é da academia B continua abrindo a tela dela.
    dono = _um("""SELECT ua.usuario_id AS id FROM usuarios_academias ua
                  JOIN roles_usuario ru ON ru.usuario_id = ua.usuario_id
                  JOIN roles r ON r.id = ru.role_id
                  WHERE ua.academia_id = %s
                    AND LOWER(r.nome) IN ('gestor academia', 'gestor_academia')
                  LIMIT 1""", (acad_b,))
    if dono:
        c = _cliente(dono["id"], "academia")
        r = c.get(url)
        checar("gestor da própria academia abre inscritos", r.status_code == 200, r.status_code)
    # Admin não é limitado.
    admin = _um("""SELECT ru.usuario_id AS id FROM roles_usuario ru JOIN roles r ON r.id = ru.role_id
                   WHERE LOWER(r.nome) IN ('administrador', 'admin') LIMIT 1""")
    if admin:
        c = _cliente(admin["id"], "admin")
        r = c.get(url)
        checar("admin abre inscritos de qualquer academia", r.status_code == 200, r.status_code)


def testar_regra_inscricoes(alvo):
    """_pode_operar_inscricoes com usuário falso (papel e escopo controlados)."""
    if not alvo:
        return
    ev_id, acad_b = alvo["evento_id"], alvo["academia_id"]
    assoc_ev = (_um("SELECT id_associacao FROM eventos_competicoes WHERE id = %s", (ev_id,))
                or {}).get("id_associacao")

    class _U:
        is_authenticated = True
        id = -1
        id_academia = id_associacao = id_federacao = None

        def __init__(self, *p, **kw):
            self.p = set(p)
            self.__dict__.update(kw)

        def has_role(self, r):
            return r in self.p

    orig_user, orig_ids = ev.current_user, ev._get_ids_academias
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        with app.test_request_context("/"):
            from flask import session
            session["modo_painel"] = "academia"
            # Mesmo que a academia apareça no escopo, aluno/responsável não operam.
            ev._get_ids_academias = lambda c: [acad_b]
            for papel in ("aluno", "responsavel"):
                ev.current_user = _U(papel, id_academia=acad_b)
                checar(f"regra: {papel} da própria academia não opera inscrições",
                       not ev._pode_operar_inscricoes(cur, ev_id, acad_b))
            ev.current_user = _U("gestor_academia")
            checar("regra: gestor com a academia no escopo opera",
                   ev._pode_operar_inscricoes(cur, ev_id, acad_b))
            ev._get_ids_academias = lambda c: [-12345]
            checar("regra: gestor sem a academia no escopo não opera",
                   not ev._pode_operar_inscricoes(cur, ev_id, acad_b))
            if assoc_ev:
                ev.current_user = _U("gestor_associacao", id_associacao=assoc_ev)
                checar("regra: associação organizadora do evento opera",
                       ev._pode_operar_inscricoes(cur, ev_id, acad_b))
                ev.current_user = _U("gestor_associacao", id_associacao=-12345)
                checar("regra: associação que não organiza o evento não opera",
                       not ev._pode_operar_inscricoes(cur, ev_id, acad_b))
            ev.current_user = _U("admin")
            checar("regra: admin opera qualquer academia",
                   ev._pode_operar_inscricoes(cur, ev_id, acad_b))
    finally:
        ev.current_user, ev._get_ids_academias = orig_user, orig_ids
        conn.close()


def testar_calendario(aluno, gestor):
    print("\nCalendário (papel e nível)\n")
    c = _cliente(aluno["id"], "academia")
    r = c.get("/calendario/evento/novo")
    checar("aluno não abre 'novo evento'", r.status_code == 302, r.status_code)
    _flashes(c)
    r = c.post("/calendario/evento/0/cancelar", data={})
    checar("aluno não cancela evento", "Permissão negada" in _flashes(c))
    r = c.post("/calendario/aprovacoes/0/aprovar")
    checar("aluno não aprova evento", r.status_code == 403, r.status_code)
    r = c.get("/calendario/eventos")
    checar("aluno não abre a gestão de eventos", r.status_code == 302, r.status_code)
    _flashes(c)

    acad_a = aluno["id_academia"]
    outra = _um("SELECT id FROM academias WHERE id <> %s ORDER BY id LIMIT 1", (acad_a,))["id"]
    assoc = (_um("SELECT id_associacao FROM academias WHERE id = %s", (acad_a,)) or {}).get("id_associacao")
    outra_assoc = _um("SELECT id FROM associacoes WHERE id <> %s ORDER BY id LIMIT 1", (assoc or 0,))

    r = c.get(f"/calendario/visualizar?nivel=academia&nivel_id={outra}")
    checar("aluno não vê calendário de outra academia",
           r.status_code == 302 and "não tem permissão" in _flashes(c), r.status_code)
    r = c.get(f"/calendario/visualizar?nivel=academia&nivel_id={acad_a}")
    checar("aluno vê o calendário da própria academia", r.status_code == 200, r.status_code)
    if assoc:
        r = c.get(f"/calendario/visualizar?nivel=associacao&nivel_id={assoc}")
        checar("aluno vê o calendário da própria associação", r.status_code == 200, r.status_code)
    if outra_assoc:
        r = c.get(f"/calendario/visualizar?nivel=associacao&nivel_id={outra_assoc['id']}")
        checar("aluno não vê calendário de outra associação", r.status_code == 302, r.status_code)
        _flashes(c)

    # Gestor da academia: gerencia a própria, não vê a de outra associação.
    g = _cliente(gestor["id"], "academia")
    with g.session_transaction() as s:
        s["academia_gerenciamento_id"] = gestor["academia_id"]
    r = g.get("/calendario/evento/novo")
    checar("gestor abre 'novo evento'", r.status_code == 200, r.status_code)
    r = g.get("/calendario/eventos")
    checar("gestor abre a gestão de eventos", r.status_code == 200, r.status_code)
    sem_vinculo = _um("""SELECT id FROM academias WHERE id <> %s
                         AND id NOT IN (SELECT academia_id FROM usuarios_academias WHERE usuario_id = %s)
                         AND id NOT IN (SELECT COALESCE(id_academia, 0) FROM usuarios WHERE id = %s)
                         ORDER BY id LIMIT 1""", (gestor["academia_id"], gestor["id"], gestor["id"]))
    if sem_vinculo:
        r = g.get(f"/calendario/visualizar?nivel=academia&nivel_id={sem_vinculo['id']}")
        checar("gestor não vê calendário de academia alheia", r.status_code == 302, r.status_code)

    # Regra pura, com usuário falso.
    class _U:
        is_authenticated = True
        id = -1
        id_academia = id_associacao = id_federacao = None

        def __init__(self, *p):
            self.p = set(p)

        def has_role(self, r):
            return r in self.p

    orig_user, orig_nivel = cal.current_user, cal._get_nivel_e_id_usuario
    try:
        cal._get_nivel_e_id_usuario = lambda: ("academia", acad_a)
        with app.test_request_context("/"):
            from flask import session
            session["modo_painel"] = "academia"
            for papeis, esperado in ((("aluno",), False), (("responsavel",), False),
                                     (("professor",), True), (("gestor_academia",), True),
                                     (("admin",), True)):
                cal.current_user = _U(*papeis)
                checar(f"_get_nivel_gestao com {papeis[0]}: {'libera' if esperado else 'nega'}",
                       (cal._get_nivel_gestao()[0] is not None) == esperado)
            session["modo_painel"] = "aluno"
            cal.current_user = _U("professor", "aluno")
            checar("professor no modo aluno não gerencia", cal._get_nivel_gestao() == (None, None))
            cal.current_user = _U("admin")
            checar("admin vê qualquer nível", cal._pode_ver_nivel("academia", outra))
    finally:
        cal.current_user, cal._get_nivel_e_id_usuario = orig_user, orig_nivel


def main():
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["TESTING"] = True
    aluno = _um(SQL_ALUNO)
    if not aluno:
        print("Sem usuário aluno para testar.")
        sys.exit(1)
    # Adesão real (de preferência com inscritos) de uma academia que não é a do aluno.
    alvo = _um("""SELECT ea.evento_id, ea.academia_id FROM eventos_competicoes_adesao ea
                  WHERE ea.aderiu = 1 AND ea.academia_id <> %s
                  ORDER BY (SELECT COUNT(*) FROM eventos_competicoes_inscricoes i
                            WHERE i.evento_id = ea.evento_id AND i.academia_id = ea.academia_id) DESC
                  LIMIT 1""", (aluno["id_academia"],))
    gestor = _um(SQL_GESTOR, ((alvo or {}).get("academia_id") or 0,))
    if not gestor:
        print("Sem usuário gestor para testar.")
        sys.exit(1)
    testar_inscricoes(aluno, gestor, alvo)
    testar_regra_inscricoes(alvo)
    testar_calendario(aluno, gestor)

    print()
    if _falhas:
        print(f"{len(_falhas)} falha(s): {', '.join(_falhas)}")
        sys.exit(1)
    print("Tudo certo.")


if __name__ == "__main__":
    main()
