"""Turmas e presenças não atravessam academias (auditoria de segurança).

* editar/cadastrar turma: a turma e o `id_academia` do formulário têm de ser
  de uma academia do usuário (admin: qualquer uma);
* `next`/Referer só levam para caminho deste site;
* relatório/histórico de presença do aluno: sem academia válida nega (antes o
  `if academia_id and ...` liberava tudo) e o aluno precisa ser da academia;
* chamada (POST): não apaga nem grava em turma de outra academia;
* lista de turmas: nome do aluno escapado antes de ir para innerHTML.

Dados reais só para leitura; as conexões das rotas são trocadas por uma que
desfaz tudo (commit vira rollback), então nada é gravado.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_isolamento_turmas_presencas.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                        # noqa: E402
from config import get_db_connection                       # noqa: E402
from blueprints.turmas import routes as tr                 # noqa: E402
from blueprints.presencas import presencas as pr           # noqa: E402
from blueprints.presencas import rotas_ata_historico as pah  # noqa: E402


def _pr(nome, valor):
    """Troca o nome em presencas.py e no módulo irmão onde moram ata,
    histórico e relatório (mesmo blueprint)."""
    for m in (pr, pah):
        if hasattr(m, nome):
            setattr(m, nome, valor)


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
    """current_user falso: autenticado, com os papéis dados."""
    is_authenticated = True
    is_active = True
    id = -1
    nome = "Teste"
    perfil = "gestor_academia"

    def __init__(self, papeis=()):
        self.papeis = set(papeis)

    def has_role(self, r):
        return r in self.papeis


class _ConexaoSemGravar:
    """Conexão real em que commit vira rollback — e registra a tentativa."""
    commits = []

    def __init__(self):
        self._c = get_db_connection()

    def cursor(self, *a, **k):
        return self._c.cursor(*a, **k)

    def commit(self):
        _ConexaoSemGravar.commits.append(1)
        self._c.rollback()

    def rollback(self):
        self._c.rollback()

    def close(self):
        try:
            self._c.rollback()
        finally:
            self._c.close()


def main():
    print("\nIsolamento de turmas e presenças\n")

    t_a = _um("SELECT TurmaID, id_academia FROM turmas WHERE id_academia IS NOT NULL ORDER BY TurmaID LIMIT 1")
    t_b = _um("SELECT TurmaID, id_academia FROM turmas WHERE id_academia IS NOT NULL AND id_academia <> %s "
              "ORDER BY TurmaID LIMIT 1", (t_a["id_academia"],))
    acad_a, acad_b = t_a["id_academia"], t_b["id_academia"]
    aluno_a = _um("SELECT id FROM alunos WHERE id_academia = %s LIMIT 1", (acad_a,))
    aluno_b = _um("""SELECT a.id FROM alunos a WHERE a.id_academia = %s
                     AND NOT EXISTS (SELECT 1 FROM alunos_academias x
                                     WHERE x.aluno_id = a.id AND x.academia_id = %s)
                     LIMIT 1""", (acad_b, acad_a))
    admin = _um("""SELECT ru.usuario_id AS id FROM roles_usuario ru JOIN roles r ON r.id = ru.role_id
                   WHERE r.chave = 'admin' LIMIT 1""")

    gestor = _Usuario({"gestor_academia"})
    adm = _Usuario({"admin"})

    orig = {
        "tr_user": tr.current_user, "tr_ids": tr._get_academias_ids,
        "tr_acads": tr.carregar_academias_do_usuario, "tr_db": tr.get_db_connection,
        "pr_user": pr.current_user, "pr_filtro": pr._get_academia_filtro_presencas,
        "pr_db": pr.get_db_connection,
    }
    tr.current_user = gestor
    tr._get_academias_ids = lambda: [acad_a]
    tr.carregar_academias_do_usuario = lambda cur: [{"id": acad_a, "nome": "A"}]
    tr.get_db_connection = _ConexaoSemGravar
    _pr("current_user", gestor)
    _pr("get_db_connection", _ConexaoSemGravar)
    app.config["WTF_CSRF_ENABLED"] = False
    try:
        # ---------------- Turmas ----------------
        with app.test_request_context("/"):
            checar("turma: academia do usuário permitida", tr._academia_permitida(str(acad_a)))
            checar("turma: academia alheia negada", not tr._academia_permitida(str(acad_b)))
            checar("turma: academia vazia/lixo negada",
                   not tr._academia_permitida(None) and not tr._academia_permitida("x"))

        with app.test_request_context("/", base_url="https://app.local"):
            v = tr._voltar_seguro
            checar("next: caminho relativo aceito", v("/turmas?x=1", padrao="/p") == "/turmas?x=1")
            checar("next: URL externa recusada", v("https://evil.com/x", padrao="/p") == "/p")
            checar("next: //host recusado", v("//evil.com", padrao="/p") == "/p")
            checar("next: barra invertida recusada", v("/\\evil.com", padrao="/p") == "/p")
            checar("next: Referer do próprio site vira caminho",
                   v(None, "https://app.local/turmas?a=2", padrao="/p") == "/turmas?a=2")
            checar("next: Referer de outro site ignorado",
                   v(None, "https://evil.com/turmas", padrao="/p") == "/p")

        editar = tr.editar_turma.__wrapped__
        cadastro = tr.cadastro_turma.__wrapped__

        _ConexaoSemGravar.commits.clear()
        with app.test_request_context(f"/turmas/editar/{t_b['TurmaID']}"):
            r = editar(t_b["TurmaID"])
            checar("editar: GET de turma de outra academia é barrado",
                   r.status_code == 302 and "/turmas" in r.location and "editar" not in r.location,
                   getattr(r, "location", r))
        form = {"nome": "ZZ", "dias_semana": ["1"], "hora_inicio": "18:00", "hora_fim": "19:00",
                "classificacao": "x", "professor_responsavel_id": "1", "id_academia": str(acad_b)}
        with app.test_request_context(f"/turmas/editar/{t_b['TurmaID']}", method="POST", data=form):
            r = editar(t_b["TurmaID"])
            checar("editar: POST em turma de outra academia não grava",
                   r.status_code == 302 and not _ConexaoSemGravar.commits)
        with app.test_request_context(f"/turmas/editar/{t_a['TurmaID']}", method="POST", data=form):
            r = editar(t_a["TurmaID"])
            checar("editar: mover turma própria para academia alheia é barrado",
                   r.status_code == 302 and f"/turmas/editar/{t_a['TurmaID']}" in r.location
                   and not _ConexaoSemGravar.commits, (r.location, _ConexaoSemGravar.commits))
        with app.test_request_context("/turmas/cadastro", method="POST", data=form):
            r = cadastro()
            checar("cadastro: turma em academia alheia é barrada",
                   r.status_code == 302 and r.location.endswith("/turmas/cadastro")
                   and not _ConexaoSemGravar.commits, (r.location, _ConexaoSemGravar.commits))
        with app.test_request_context(f"/turmas/editar/{t_a['TurmaID']}?next=https://evil.com/"):
            html = editar(t_a["TurmaID"])
            checar("editar: turma própria abre e ignora next externo",
                   isinstance(html, str) and 'name="next" value="https://evil.com' not in html)

        # Admin continua vendo turma de qualquer academia.
        tr.current_user = adm
        with app.test_request_context(f"/turmas/editar/{t_b['TurmaID']}"):
            html = editar(t_b["TurmaID"])
            checar("editar: admin abre turma de outra academia", isinstance(html, str))
        tr.current_user = gestor

        # ---------------- Presenças ----------------
        relatorio = pah.relatorio_presenca_aluno.__wrapped__
        historico = pah.historico_presenca_ajax.__wrapped__

        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            with app.test_request_context("/"):
                checar("presença: aluno da academia visível", pah._aluno_visivel(cur, aluno_a["id"], acad_a))
                checar("presença: aluno de outra academia negado",
                       not pah._aluno_visivel(cur, aluno_b["id"], acad_a))
                checar("presença: sem academia válida nega", not pah._aluno_visivel(cur, aluno_a["id"], None))
                checar("chamada: turma própria liberada", pr._turma_da_academia(cur, t_a["TurmaID"], acad_a))
                checar("chamada: turma alheia negada", not pr._turma_da_academia(cur, t_b["TurmaID"], acad_a))
                checar("chamada: sem academia nega", not pr._turma_da_academia(cur, t_a["TurmaID"], None))
                _pr("current_user", adm)
                checar("presença: admin não é limitado",
                       pah._aluno_visivel(cur, aluno_b["id"], None)
                       and pr._turma_da_academia(cur, t_b["TurmaID"], acad_a))
                _pr("current_user", gestor)
        finally:
            conn.close()

        # ?academia_id=999999 → filtro devolve None: antes liberava tudo.
        _pr("_get_academia_filtro_presencas", lambda: None)
        with app.test_request_context(f"/historico_presenca_ajax/{aluno_b['id']}?academia_id=999999"):
            r = historico(aluno_b["id"])
            checar("histórico: academia inexistente não libera aluno", r[1] == 403)
        with app.test_request_context(f"/presencas/relatorio/{aluno_b['id']}?academia_id=999999"):
            r = relatorio(aluno_b["id"])
            checar("relatório: academia inexistente não libera aluno",
                   getattr(r, "status_code", 200) == 302)
        _pr("_get_academia_filtro_presencas", lambda: acad_a)
        with app.test_request_context(f"/historico_presenca_ajax/{aluno_b['id']}"):
            r = historico(aluno_b["id"])
            checar("histórico: aluno de outra academia negado", r[1] == 403)
        with app.test_request_context(f"/historico_presenca_ajax/{aluno_a['id']}"):
            r = historico(aluno_a["id"])
            checar("histórico: aluno da academia segue liberado",
                   getattr(r, "status_code", None) == 200, r)
        with app.test_request_context(f"/presencas/relatorio/{aluno_a['id']}"):
            r = relatorio(aluno_a["id"])
            checar("relatório: aluno da academia segue liberado", isinstance(r, str))

        registro = pr.registro_presenca.__wrapped__
        _ConexaoSemGravar.commits.clear()
        with app.test_request_context("/registro_presenca", method="POST",
                                      data={"turma_id": str(t_b["TurmaID"]), "data_presenca": "2000-01-01",
                                            "horario_aula": "18:00"}):
            r = registro()
            # O commit das tabelas auxiliares (CREATE IF NOT EXISTS) roda antes;
            # o que importa é que nada depois dele foi tentado.
            n_commits = len(_ConexaoSemGravar.commits)
            checar("chamada: POST em turma de outra academia é barrado",
                   r.status_code == 302 and r.location.endswith("/presencas") and n_commits <= 1,
                   (r.location, n_commits))

        # ---------------- XSS na lista de turmas ----------------
        src = (ROOT / "templates/turmas/lista_turmas.html").read_text(encoding="utf-8")
        checar("lista de turmas: nome do aluno escapado",
               "function esc(" in src and "+ (a.nome || '-') +" not in src
               and src.count("esc(a.nome || '-')") == 2)
    finally:
        tr.current_user, tr._get_academias_ids = orig["tr_user"], orig["tr_ids"]
        tr.carregar_academias_do_usuario, tr.get_db_connection = orig["tr_acads"], orig["tr_db"]
        _pr("current_user", orig["pr_user"])
        _pr("_get_academia_filtro_presencas", orig["pr_filtro"])
        _pr("get_db_connection", orig["pr_db"])

    # Fluxo real com admin (só GET): a tela de edição abre e não volta para fora.
    if admin:
        cli = app.test_client()
        with cli.session_transaction() as s:
            s["_user_id"] = str(admin["id"])
            s["_fresh"] = True
            s["modo_painel"] = "academia"
            s["academia_gerenciamento_id"] = acad_b
        r = cli.get(f"/turmas/editar/{t_b['TurmaID']}?next=https://evil.com/",
                    headers={"Referer": "https://evil.com/"})
        import re
        volta = re.search(r'name="next" value="([^"]*)"', r.get_data(as_text=True))
        checar("admin (cliente real): edição abre e o voltar não aponta para fora",
               r.status_code == 200 and volta and volta.group(1).startswith("/")
               and "evil.com" not in volta.group(1), (r.status_code, volta and volta.group(1)))

    print()
    if _falhas:
        print(f"{len(_falhas)} falha(s): {_falhas}")
        sys.exit(1)
    print("Tudo certo.")


if __name__ == "__main__":
    main()
