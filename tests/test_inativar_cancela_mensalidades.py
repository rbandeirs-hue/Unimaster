"""Inativar aluno cancela as mensalidades em aberto que vencem depois.

Roda contra o banco real numa academia de id negativo, criada e apagada a cada
execução.  Uso:  PYTHONPATH=. .venv/bin/python tests/test_inativar_cancela_mensalidades.py
"""
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                             # noqa: E402
from config import get_db_connection                            # noqa: E402
from utils.cancelar_mensalidades import cancelar_mensalidades_futuras  # noqa: E402

ACADEMIA = -9993
HOJE = date.today()
falhas = []


def checar(nome, cond, det=""):
    print(("  PASSOU  " if cond else "  FALHOU  ") + nome + (f"  [{det}]" if det and not cond else ""))
    if not cond:
        falhas.append(nome)


def limpar(cur):
    cur.execute("SELECT id FROM alunos WHERE id_academia = %s", (ACADEMIA,))
    alunos = [r["id"] for r in cur.fetchall() or []]
    cur.execute("SELECT id FROM cobranca_grupo WHERE id_academia = %s", (ACADEMIA,))
    grupos = [r["id"] for r in cur.fetchall() or []]
    if grupos:
        ph = ",".join(["%s"] * len(grupos))
        cur.execute(f"DELETE FROM cobranca_grupo_item WHERE grupo_id IN ({ph})", tuple(grupos))
    cur.execute("DELETE FROM cobranca_grupo WHERE id_academia = %s", (ACADEMIA,))
    cur.execute("DELETE FROM familia_cobranca WHERE id_academia = %s", (ACADEMIA,))
    cur.execute("DELETE FROM fin_auditoria WHERE id_academia = %s", (ACADEMIA,))
    if alunos:
        ph = ",".join(["%s"] * len(alunos))
        cur.execute(f"DELETE FROM mensalidade_aluno WHERE aluno_id IN ({ph})", tuple(alunos))
    cur.execute("DELETE FROM mensalidades WHERE id_academia = %s", (ACADEMIA,))
    cur.execute("DELETE FROM alunos WHERE id_academia = %s", (ACADEMIA,))
    cur.execute("DELETE FROM academias WHERE id = %s", (ACADEMIA,))


with app.app_context():
    c = get_db_connection()
    cur = c.cursor(dictionary=True)
    try:
        limpar(cur); c.commit()
        cur.execute("INSERT INTO academias (id, nome) VALUES (%s,'Academia teste inativar')", (ACADEMIA,))
        cur.execute("INSERT INTO alunos (nome, id_academia, status) VALUES ('ZZ Inativar',%s,'ativo')", (ACADEMIA,))
        aluno = cur.lastrowid
        cur.execute("INSERT INTO mensalidades (nome, valor, id_academia, ativo) VALUES ('ZZ Plano',100,%s,1)", (ACADEMIA,))
        plano = cur.lastrowid

        def mens(venc, status):
            cur.execute("""INSERT INTO mensalidade_aluno (aluno_id, mensalidade_id, valor, data_vencimento, status)
                           VALUES (%s,%s,100,%s,%s)""", (aluno, plano, venc, status))
            return cur.lastrowid

        vencida = mens(HOJE - timedelta(days=5), "atrasado")
        vence_hoje = mens(HOJE, "pendente")
        futura1 = mens(HOJE + timedelta(days=10), "pendente")
        futura2 = mens(HOJE + timedelta(days=40), "pendente")
        futura_paga = mens(HOJE + timedelta(days=70), "pago")

        # futura1 está numa cobrança de família com um irmão (item de 50)
        cur.execute("""INSERT INTO familia_cobranca (id_academia, responsavel_cpf, responsavel_nome, ativo)
                       VALUES (%s,'99988877766','Resp',1)""", (ACADEMIA,))
        fam = cur.lastrowid
        cur.execute("""INSERT INTO cobranca_grupo (familia_id, id_academia, competencia, data_vencimento,
                                                   valor_total, status, link)
                       VALUES (%s,%s,%s,%s,150,'pendente','https://x')""",
                    (fam, ACADEMIA, HOJE.replace(day=1), HOJE + timedelta(days=10)))
        grupo = cur.lastrowid
        cur.execute("""INSERT INTO cobranca_grupo_item (grupo_id, aluno_id, valor, origem, registro_id, mensalidade_aluno_id)
                       VALUES (%s,%s,100,'mensalidade',%s,%s)""", (grupo, aluno, futura1, futura1))
        cur.execute("""INSERT INTO cobranca_grupo_item (grupo_id, aluno_id, valor, origem, registro_id)
                       VALUES (%s,%s,50,'avulsa',0)""", (grupo, aluno))
        c.commit()

        n, reemitir = cancelar_mensalidades_futuras(cur, aluno, usuario_id=None)
        c.commit()

        def st(i):
            cur.execute("SELECT status FROM mensalidade_aluno WHERE id=%s", (i,))
            return cur.fetchone()["status"]

        checar("cancela as 2 futuras em aberto", n == 2, n)
        checar("futura1 cancelada", st(futura1) == "cancelado")
        checar("futura2 cancelada", st(futura2) == "cancelado")
        checar("vencida continua em aberto", st(vencida) == "atrasado")
        checar("a que vence hoje continua", st(vence_hoje) == "pendente")
        checar("paga não é tocada", st(futura_paga) == "pago")
        cur.execute("SELECT valor_total, status FROM cobranca_grupo WHERE id=%s", (grupo,))
        g = cur.fetchone()
        checar("família refeita sem o mês", float(g["valor_total"]) == 50.0 and g["status"] == "pendente", g)
        checar("avisa para reemitir link", reemitir == 1, reemitir)
        cur.execute("SELECT COUNT(*) AS n FROM fin_auditoria WHERE id_academia=%s AND acao='cancelamento'", (ACADEMIA,))
        checar("auditoria gravada", cur.fetchone()["n"] == 2)

        n2, _ = cancelar_mensalidades_futuras(cur, aluno)
        checar("rodar de novo não cancela nada", n2 == 0, n2)
    finally:
        limpar(cur); c.commit(); cur.close(); c.close()

print("\nOK" if not falhas else f"\n{len(falhas)} falha(s)")
sys.exit(1 if falhas else 0)
