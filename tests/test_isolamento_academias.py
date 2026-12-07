"""Uma academia não mexe no que é de outra (Lote 2 da auditoria de segurança).

Cada cenário é um caminho que existia: o id vinha do formulário/URL e só o
nome do papel era conferido. Os testes chamam as travas direto, com dados
reais só para leitura; o que poderia gravar vira espião ou é desfeito.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_isolamento_academias.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                      # noqa: E402
from tests._espelho import espelhar  # noqa: E402
from config import get_db_connection                     # noqa: E402
from blueprints.financeiro import routes as fin_routes   # noqa: E402
from blueprints.aluno import alunos as alunos_bp         # noqa: E402
from utils import financeiro_core as fin                 # noqa: E402
from utils import alunos_academias as aa                 # noqa: E402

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
    """current_user falso: autenticado, sem papel de admin."""
    is_authenticated = True
    id = -1

    def __init__(self, papeis=()):
        self.papeis = set(papeis)

    def has_role(self, r):
        return r in self.papeis


def main():
    print("\nIsolamento entre academias\n")

    # Duas academias com alunos e contas.
    conta_a = _um("SELECT id, id_academia FROM fin_contas ORDER BY id_academia, id LIMIT 1")
    conta_b = _um("SELECT id, id_academia FROM fin_contas WHERE id_academia <> %s ORDER BY id LIMIT 1",
                  (conta_a["id_academia"],))
    acad_a, acad_b = conta_a["id_academia"], conta_b["id_academia"]
    aluno_b = _um("""SELECT a.id FROM alunos a WHERE a.id_academia = %s
                     AND NOT EXISTS (SELECT 1 FROM alunos_academias x
                                     WHERE x.aluno_id = a.id AND x.academia_id = %s)
                     LIMIT 1""", (acad_b, acad_a))
    aluno_a = _um("SELECT id FROM alunos WHERE id_academia = %s LIMIT 1", (acad_a,))

    with app.app_context():
        # 1) Cobrança para aluno de outra academia.
        checar("cobrança: aluno de outra academia é recusado",
               fin_routes._alunos_fora_da_academia([aluno_b["id"]], acad_a) == [aluno_b["id"]])
        checar("cobrança: aluno da própria academia passa",
               fin_routes._alunos_fora_da_academia([aluno_a["id"]], acad_a) == [])

        # 2) Transferência com conta de outra academia.
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            from datetime import date
            try:
                fin.transferir(conn, cur, id_academia=acad_a, id_conta_origem=conta_b["id"],
                               id_conta_destino=conta_a["id"], valor=1, data=date.today(), usuario_id=None)
                recusou = False
            except fin.ErroFinanceiro:
                recusou = True
            checar("transferência: conta de outra academia é recusada", recusou)
        finally:
            conn.rollback()
            conn.close()

    # 3) Quitar a família de outra academia.
    grupo = _um("SELECT g.id, g.id_academia, i.registro_id, COALESCE(i.origem,'mensalidade') AS origem "
                "FROM cobranca_grupo g JOIN cobranca_grupo_item i ON i.grupo_id = g.id "
                "WHERE g.status <> 'pago' LIMIT 1")
    if grupo:
        chamadas = []
        import utils.cobranca_familia as cf
        orig_baixar, orig_ids = cf.baixar_grupo, fin_routes._get_academias_ids
        cf.baixar_grupo = lambda *a, **k: chamadas.append(a) or True
        espelhar(fin_routes, "_get_academias_ids", lambda: [-12345])
        try:
            with app.test_request_context("/"):
                r = fin_routes._quitar_familia_se_grupo(grupo["registro_id"], tipo=grupo["origem"])
            checar("família de outra academia não é quitada", r is None and not chamadas, (r, chamadas))
            espelhar(fin_routes, "_get_academias_ids", lambda: [grupo["id_academia"]])
            with app.test_request_context("/"):
                fin_routes._quitar_familia_se_grupo(grupo["registro_id"], tipo=grupo["origem"])
            checar("família da própria academia segue quitável", len(chamadas) == 1, chamadas)
        finally:
            cf.baixar_grupo = orig_baixar
            espelhar(fin_routes, "_get_academias_ids", orig_ids)
    else:
        print("  PULADO   sem cobrança familiar para testar")

    # 4) Vínculo de aluno: só quem administra a academia principal dele.
    # _pode_gerir_vinculos mora em rotas_situacao.py: os nomes são trocados lá.
    from blueprints.aluno import rotas_situacao as sit
    orig_user, orig_ids = sit.current_user, sit._get_academias_ids
    sit.current_user = _Usuario({"gestor_academia"})
    sit._get_academias_ids = lambda: [acad_a]
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        with app.test_request_context("/"):
            checar("vínculo: gestor de A não mexe em aluno de B",
                   not alunos_bp._pode_gerir_vinculos(cur, aluno_b["id"]))
            checar("vínculo: gestor de A mexe em aluno de A",
                   alunos_bp._pode_gerir_vinculos(cur, aluno_a["id"]))
            checar("vínculo: remover o vínculo com A é permitido a A",
                   alunos_bp._pode_gerir_vinculos(cur, aluno_b["id"], acad_a))
    finally:
        sit.current_user, sit._get_academias_ids = orig_user, orig_ids
        conn.close()

    # 5) Aluno de academia independente não pode ser vinculado a outra.
    indep = _um("""SELECT a.id, a.id_academia FROM alunos a JOIN academias ac ON ac.id = a.id_academia
                   WHERE ac.id_associacao IS NULL AND a.id_associacao IS NULL LIMIT 1""")
    if indep:
        outra = _um("SELECT id FROM academias WHERE id <> %s LIMIT 1", (indep["id_academia"],))
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True, buffered=True)
        try:
            ok, _msg = aa.vincular(cur, indep["id"], outra["id"])
            checar("aluno de academia independente não é vinculado a outra", not ok, _msg)
        finally:
            conn.rollback()
            conn.close()
    else:
        print("  PULADO   sem academia independente com alunos")

    print()
    if _falhas:
        print(f"FALHARAM {len(_falhas)}: {', '.join(_falhas)}")
        sys.exit(1)
    print("Todos os cenários passaram.")


if __name__ == "__main__":
    main()
