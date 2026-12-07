"""Isolamento entre academias: estoque, professores, graduação e financeiro.

Cenários da auditoria em que o id vinha do formulário/URL e não se conferia
de quem era: local de estoque, fatura de repasse, usuário a virar professor,
aluno da graduação, cobranças de colega e as checagens `if academia_id and`.

Nada grava no banco: as rotas rodam desembrulhadas (sem os decoradores), com
current_user falso, espiões no lugar das gravações e uma conexão que recusa
INSERT/UPDATE/DELETE e transforma commit em rollback.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_isolamento_estoque_prof_grad.py
"""
import inspect
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                         # noqa: E402
from config import get_db_connection                        # noqa: E402
from blueprints.estoque import routes as est_routes         # noqa: E402
from blueprints.professores import routes as prof_routes    # noqa: E402
from blueprints.aluno import alunos as alunos_bp            # noqa: E402
from blueprints.financeiro import routes as fin_routes      # noqa: E402
import utils.permissoes as permissoes                       # noqa: E402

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
    """current_user falso: autenticado, com os papéis dados, todas as permissões."""
    is_authenticated = True

    def __init__(self, papeis=(), uid=-1):
        self.papeis = set(papeis)
        self.id = uid

    def has_role(self, r):
        return r in self.papeis

    def has_permission(self, *_):
        return True


class _CursorSoLeitura:
    """Cursor real que recusa gravação (e anota a tentativa)."""

    def __init__(self, cur, gravacoes):
        self._cur = cur
        self._gravacoes = gravacoes

    def execute(self, sql, params=None):
        if sql.strip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE"):
            self._gravacoes.append(sql.strip()[:60])
            raise RuntimeError("teste: gravação bloqueada")
        return self._cur.execute(sql, params)

    def __getattr__(self, nome):
        return getattr(self._cur, nome)


class _ConnSoLeitura:
    def __init__(self, gravacoes):
        self._conn = get_db_connection()
        self._gravacoes = gravacoes

    def cursor(self, *a, **k):
        return _CursorSoLeitura(self._conn.cursor(*a, **k), self._gravacoes)

    def commit(self):
        self._conn.rollback()

    def __getattr__(self, nome):
        return getattr(self._conn, nome)


@contextmanager
def _trocar(modulo, **novos):
    antigos = {k: getattr(modulo, k) for k in novos}
    for k, v in novos.items():
        setattr(modulo, k, v)
    try:
        yield
    finally:
        for k, v in antigos.items():
            setattr(modulo, k, v)


class _Espiao:
    def __init__(self, retorno=None):
        self.chamadas = []
        self.retorno = retorno

    def __call__(self, *a, **k):
        self.chamadas.append((a, k))
        return self.retorno


def _flashes():
    lista = []
    return lista, (lambda msg, cat=None: lista.append(msg))


# ---------------------------------------------------------------- estoque
def testar_estoque():
    print("\nEstoque")
    ctx_a = {"tipo": "academia", "id": -10, "nome": "A", "dono": {"id_academia": -10},
             "id_associacao": None, "permite_negativo": False}
    movimentar = inspect.unwrap(est_routes.movimentar)
    transferir = inspect.unwrap(est_routes.transferir)
    quitar = inspect.unwrap(est_routes.repasse_quitar)
    _, flash = _flashes()
    comuns = dict(current_user=_Usuario({"gestor_academia"}), flash=flash,
                  _exigir_contexto=lambda: ctx_a,
                  _locais=lambda ctx, incluir_consignado=True: [{"id": -100}],
                  _alunos=lambda ctx: [{"id": -5}])

    def post_mov(form):
        esp = _Espiao(1)
        with _trocar(est_routes, **comuns), _trocar(est_routes.est, movimentar=esp), \
                app.test_request_context("/estoque/movimentar", method="POST", data=form):
            movimentar()
        return len(esp.chamadas)

    base = {"sentido": "E", "motivo": "compra", "variacao_id": "1", "quantidade": "1"}
    checar("movimentar: local de outro contexto é recusado",
           post_mov(dict(base, local_id="-999")) == 0)
    checar("movimentar: aluno de outra academia é recusado",
           post_mov(dict(base, local_id="-100", aluno_id="-77")) == 0)
    checar("movimentar: local do contexto passa",
           post_mov(dict(base, local_id="-100", aluno_id="-5")) == 1)

    def post_transf(origem, destino):
        esp = _Espiao(1)
        with _trocar(est_routes, **comuns), _trocar(est_routes.est, transferir=esp), \
                app.test_request_context("/estoque/transferir", method="POST",
                                         data={"variacao_id": "1", "quantidade": "1",
                                               "origem_local_id": origem,
                                               "destino_local_id": destino}):
            transferir()
        return len(esp.chamadas)

    checar("transferir: origem de outro contexto é recusada", post_transf("-999", "-100") == 0)
    checar("transferir: destino de outro contexto é recusado", post_transf("-100", "-999") == 0)
    comuns_dois = dict(comuns, _locais=lambda ctx, incluir_consignado=True: [{"id": -100}, {"id": -101}])
    esp = _Espiao(1)
    with _trocar(est_routes, **comuns_dois), _trocar(est_routes.est, transferir=esp), \
            app.test_request_context("/estoque/transferir", method="POST",
                                     data={"variacao_id": "1", "quantidade": "1",
                                           "origem_local_id": "-100", "destino_local_id": "-101"}):
        transferir()
    checar("transferir: dois locais do contexto passam", len(esp.chamadas) == 1)

    # Repasse: fatura -50 é da associação -7. Conexão falsa responde só a ela.
    class _CurFat:
        def execute(self, sql, params):
            self.r = {"id": -50} if tuple(params) == (-50, -7) else None

        def fetchone(self):
            return self.r

        def close(self):
            pass

    class _ConnFat:
        def cursor(self, **_):
            return _CurFat()

        def close(self):
            pass

    def post_quitar(ctx, papeis=("gestor_associacao",)):
        esp = _Espiao({"valor": 0.0})
        with _trocar(est_routes, current_user=_Usuario(papeis), flash=flash,
                     _contexto=lambda: ctx, get_db_connection=lambda: _ConnFat()), \
                _trocar(est_routes.venda, quitar_fatura=esp), \
                app.test_request_context("/estoque/repasses/-50/quitar", method="POST"):
            quitar(-50)
        return len(esp.chamadas)

    ctx_assoc = lambda aid: {"tipo": "associacao", "id": aid, "nome": "X",  # noqa: E731
                             "dono": {"id_associacao": aid}, "permite_negativo": False}
    checar("repasse: sem contexto não quita", post_quitar(None) == 0)
    checar("repasse: academia não quita", post_quitar(ctx_a, ("gestor_academia",)) == 0)
    checar("repasse: outra associação não quita", post_quitar(ctx_assoc(-8)) == 0)
    checar("repasse: associação dona quita", post_quitar(ctx_assoc(-7)) == 1)
    checar("repasse: admin quita", post_quitar(None, ("admin",)) == 1)


# -------------------------------------------------------------- graduação
def testar_graduacao():
    print("\nGraduação")
    aluno = _um("SELECT id, id_academia FROM alunos WHERE id_academia IS NOT NULL LIMIT 1")
    outra = _um("""SELECT id FROM academias WHERE id <> %s AND id NOT IN
                   (SELECT academia_id FROM alunos_academias WHERE aluno_id = %s) LIMIT 1""",
                (aluno["id_academia"], aluno["id"]))
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        def pode(ids, papeis=("professor",)):
            with _trocar(alunos_bp, current_user=_Usuario(papeis), _get_academias_ids=lambda: ids):
                return alunos_bp._graduacao_aluno_permitido(cur, aluno["id"])
        checar("graduação: lista de academias vazia nega", pode([]) is False)
        checar("graduação: aluno de outra academia nega", pode([outra["id"]]) is False)
        checar("graduação: aluno da academia passa", pode([aluno["id_academia"]]) is True)
        checar("graduação: admin passa mesmo sem lista", pode([], ("admin",)) is True)
    finally:
        conn.close()

    # As duas rotas usam a trava (com conexão que não grava).
    for nome, fn, args, form in (
        ("registrar", alunos_bp.registrar_graduacao, (aluno["id"],),
         {"graduacao_id": "1", "data": "2020-01-01"}),
        ("excluir", alunos_bp.excluir_graduacao, (aluno["id"], -1), {}),
    ):
        gravacoes, (msgs, flash) = [], _flashes()
        with _trocar(alunos_bp, current_user=_Usuario({"professor"}), flash=flash,
                     _get_academias_ids=lambda: [],
                     get_db_connection=lambda: _ConnSoLeitura(gravacoes)), \
                app.test_request_context("/x", method="POST", data=form):
            inspect.unwrap(fn)(*args)
        checar(f"graduação/{nome}: professor sem academia é barrado",
               not gravacoes and any("Sem permissão" in m for m in msgs), f"{gravacoes} {msgs}")


# ------------------------------------------------------------- professores
def testar_professores():
    print("\nProfessores")
    acad = _um("SELECT academia_id AS id FROM usuarios_academias LIMIT 1")
    estranho = _um("""SELECT u.id FROM usuarios u WHERE u.ativo = 1 AND NOT EXISTS
                      (SELECT 1 FROM usuarios_academias ua
                       WHERE ua.usuario_id = u.id AND ua.academia_id = %s) LIMIT 1""",
                   (acad["id"],))
    cadastrar = inspect.unwrap(prof_routes.cadastrar)

    def post(uid, papeis):
        gravacoes, (msgs, flash) = [], _flashes()
        with _trocar(prof_routes, current_user=_Usuario(papeis), flash=flash,
                     _academia_permitida=lambda a: True,
                     render_template=lambda *a, **k: "",
                     get_db_connection=lambda: _ConnSoLeitura(gravacoes)), \
                app.test_request_context("/x", method="POST", data={"usuario_id": str(uid)}):
            cadastrar(acad["id"])
        return gravacoes, msgs

    gravacoes, msgs = post(estranho["id"], {"gestor_academia"})
    checar("professor: usuário fora da academia é recusado antes de gravar",
           not gravacoes and any("não encontrado" in m for m in msgs), f"{gravacoes} {msgs}")
    # Caso legítimo: um usuário que a própria tela oferece (sem _papel_acad,
    # que depende da migração MM-14 — basta ter o vínculo e o papel).
    legit = _um("""SELECT ua.usuario_id AS uid, ua.academia_id AS aid
                   FROM usuarios_academias ua
                   JOIN usuarios u ON u.id = ua.usuario_id AND u.ativo = 1
                   JOIN roles_usuario ru ON ru.usuario_id = u.id
                   JOIN roles r ON r.id = ru.role_id AND r.chave = 'professor'
                   WHERE u.id NOT IN (SELECT usuario_id FROM professores
                                      WHERE usuario_id IS NOT NULL
                                        AND id_academia = ua.academia_id)
                   LIMIT 1""")
    if legit:
        acad_orig = acad["id"]
        acad["id"] = legit["aid"]
        gravacoes, msgs = post(legit["uid"], {"gestor_academia"})
        acad["id"] = acad_orig
        checar("professor: usuário oferecido na tela passa (chega ao INSERT)",
               any(g.startswith("INSERT INTO professores") for g in gravacoes),
               f"{gravacoes} {msgs}")
    else:
        print("  (sem usuário professor livre para o caso legítimo)")
    gravacoes, _ = post(estranho["id"], {"admin"})
    checar("professor: admin não é limitado (chega ao INSERT, bloqueado no teste)",
           any(g.startswith("INSERT INTO professores") for g in gravacoes), str(gravacoes))

    with _trocar(prof_routes, current_user=_Usuario({"professor"}, uid=-1)):
        checar("professor: _academia_permitida nega sem vínculo",
               prof_routes._academia_permitida(acad["id"]) is False)


# -------------------------------------------------------------- financeiro
def testar_financeiro():
    print("\nFinanceiro")
    ma = _um("""SELECT ma.aluno_id, a.id_academia FROM mensalidade_aluno ma
                JOIN alunos a ON a.id = ma.aluno_id LIMIT 1""")
    json_fn = inspect.unwrap(fin_routes.cobrancas_por_aluno_json)

    def consulta(gestao, dono):
        with _trocar(fin_routes, _get_academia_id=lambda: ma["id_academia"],
                     _get_academias_ids=lambda: [ma["id_academia"]],
                     _atualizar_status_atrasadas=lambda *a, **k: None,
                     get_db_connection=lambda: _ConnSoLeitura([])), \
                _trocar(permissoes, eh_gestao=lambda: gestao,
                        aluno_e_do_usuario=lambda aid: dono), \
                app.test_request_context(f"/x?aluno_id={ma['aluno_id']}"):
            r = json_fn()
        return r[1] if isinstance(r, tuple) else r.status_code

    checar("cobranças json: aluno lendo colega recebe 403", consulta(False, False) == 403)
    checar("cobranças json: aluno lendo o próprio passa", consulta(False, True) == 200)
    checar("cobranças json: equipe passa", consulta(True, False) == 200)

    # `if academia_id and ...`: sem academia agora nega.
    casos = [
        ("gerar_cobranca_asaas", _um("SELECT id FROM mensalidade_aluno LIMIT 1"), "POST"),
        ("gerar_cobranca_asaas_avulsa", _um("SELECT id FROM cobranca_avulsa LIMIT 1"), "POST"),
        ("assinatura_recorrente_link", _um("SELECT id FROM assinaturas_recorrentes LIMIT 1"), "GET"),
        ("cancelar_assinatura_recorrente",
         _um("SELECT id FROM assinaturas_recorrentes LIMIT 1"), "POST"),
    ]
    for nome, linha, metodo in casos:
        if not linha:
            print(f"  (sem dados para {nome})")
            continue
        gravacoes, (msgs, flash) = [], _flashes()
        # A rota pode morar num módulo irmão de routes.py (mesmo blueprint):
        # os nomes são trocados lá.
        modulo = sys.modules[getattr(fin_routes, nome).__module__]
        with _trocar(modulo, current_user=_Usuario({"gestor_academia"}), flash=flash,
                     _get_academia_id=lambda: None,
                     get_db_connection=lambda: _ConnSoLeitura(gravacoes)), \
                app.test_request_context("/x", method=metodo):
            inspect.unwrap(getattr(fin_routes, nome))(linha["id"])
        checar(f"{nome}: sem academia nega", not gravacoes
               and any("permiss" in m.lower() for m in msgs), f"{gravacoes} {msgs}")


def main():
    print("\nIsolamento: estoque, professores, graduação, financeiro")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.app_context():
        testar_estoque()
        testar_graduacao()
        testar_professores()
        testar_financeiro()
    print()
    if _falhas:
        print(f"{len(_falhas)} falha(s).")
        sys.exit(1)
    print("Tudo certo.")


if __name__ == "__main__":
    main()
