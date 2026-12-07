"""Gerar cobranças de vários meses ("Repetir até") e mês seguinte em dezembro.

Roda contra o banco real numa academia de id negativo, criada e apagada a cada
execução.  Uso:  PYTHONPATH=. .venv/bin/python tests/test_cobrancas_gerar_periodo.py
"""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                    # noqa: E402
from config import get_db_connection   # noqa: E402

ACADEMIA = -9992
falhas = []


def checar(nome, cond, det=""):
    print(("  PASSOU  " if cond else "  FALHOU  ") + nome + (f"  [{det}]" if det and not cond else ""))
    if not cond:
        falhas.append(nome)


def limpar(cur):
    cur.execute("SELECT id FROM alunos WHERE id_academia = %s", (ACADEMIA,))
    alunos = [r["id"] for r in cur.fetchall() or []]
    if alunos:
        ph = ",".join(["%s"] * len(alunos))
        cur.execute(f"DELETE FROM mensalidade_aluno WHERE aluno_id IN ({ph})", tuple(alunos))
    cur.execute("DELETE FROM mensalidades WHERE id_academia = %s", (ACADEMIA,))
    cur.execute("DELETE FROM alunos WHERE id_academia = %s", (ACADEMIA,))
    cur.execute("DELETE FROM academias WHERE id = %s", (ACADEMIA,))


def main():
    app.config["WTF_CSRF_ENABLED"] = False
    c = get_db_connection()
    c.autocommit = True
    cur = c.cursor(dictionary=True)
    try:
        limpar(cur)
        cur.execute("INSERT INTO academias (id, nome) VALUES (%s,'Academia teste periodo')", (ACADEMIA,))
        cur.execute("INSERT INTO alunos (nome, id_academia, status, ativo) VALUES ('ZZ Periodo A',%s,'ativo',1)", (ACADEMIA,))
        a1 = cur.lastrowid
        cur.execute("INSERT INTO alunos (nome, id_academia, status, ativo) VALUES ('ZZ Periodo B',%s,'ativo',1)", (ACADEMIA,))
        a2 = cur.lastrowid
        cur.execute("INSERT INTO mensalidades (nome, valor, id_academia, ativo) VALUES ('ZZ Plano',100,%s,1)", (ACADEMIA,))
        plano = cur.lastrowid
        # B já tem março/2027: fica de fora só desse mês.
        cur.execute("""INSERT INTO mensalidade_aluno (aluno_id, mensalidade_id, valor, data_vencimento, status, status_pagamento)
                       VALUES (%s,%s,100,'2027-03-05','pendente','pendente')""", (a2, plano))

        # O admin de teste não tem a academia negativa entre as dele: fixa a
        # academia do painel e libera o módulo financeiro só neste processo.
        import blueprints.financeiro.painel as painel
        import utils.modulos as modulos
        orig = (painel._get_academia_id, modulos.tem_financeiro)
        painel._get_academia_id = lambda: ACADEMIA
        modulos.tem_financeiro = lambda _aid: True

        cli = app.test_client()
        with cli.session_transaction() as s:
            s["_user_id"] = "3"
            s["_fresh"] = True
            s["modo_painel"] = "academia"
            s["academia_gerenciamento_id"] = ACADEMIA

        r = cli.get(f"/financeiro/painel/cobrancas?academia_id={ACADEMIA}&mes=2027-01")
        h = r.get_data(as_text=True)
        checar("tela de jan/2027 abre", r.status_code == 200, r.status_code)
        checar("campo Repetir até presente", 'name="ate_mes"' in h)
        checar("seletor de outro mês presente", 'type="month" name="mes"' in h)

        r = cli.post("/financeiro/painel/cobrancas/gerar", data={
            "academia_id": ACADEMIA, "mes": "2027-01", "ate_mes": "2027-12",
            "aluno_id": [a1, a2], "plano_id": plano, "dia_vencimento": 31})
        checar("POST redireciona", r.status_code == 302, r.status_code)

        cur.execute("SELECT aluno_id, data_vencimento FROM mensalidade_aluno WHERE aluno_id IN (%s,%s) ORDER BY aluno_id, data_vencimento", (a1, a2))
        linhas = cur.fetchall()
        de_a = [l["data_vencimento"] for l in linhas if l["aluno_id"] == a1]
        de_b = [l["data_vencimento"] for l in linhas if l["aluno_id"] == a2]
        checar("A recebeu 12 meses", len(de_a) == 12, len(de_a))
        checar("B: 11 novas + a de março já existente", len(de_b) == 12, len(de_b))
        checar("dia 31 encaixado em fevereiro", date(2027, 2, 28) in de_a, de_a[:3])
        checar("dia 31 em abril vira 30", date(2027, 4, 30) in de_a)
        checar("vai até dezembro", max(de_a) == date(2027, 12, 31), max(de_a))
        checar("março de B não duplicou", sum(1 for d in de_b if d.month == 3) == 1)

        # De novo: nada novo.
        cli.post("/financeiro/painel/cobrancas/gerar", data={
            "academia_id": ACADEMIA, "mes": "2027-01", "ate_mes": "2027-12",
            "aluno_id": [a1, a2], "plano_id": plano, "dia_vencimento": 10})
        cur.execute("SELECT COUNT(*) n FROM mensalidade_aluno WHERE aluno_id IN (%s,%s)", (a1, a2))
        checar("repetir não duplica", cur.fetchone()["n"] == 24)

        # Sem "Repetir até": só o mês.
        cur.execute("INSERT INTO alunos (nome, id_academia, status, ativo) VALUES ('ZZ Periodo C',%s,'ativo',1)", (ACADEMIA,))
        a3 = cur.lastrowid
        cli.post("/financeiro/painel/cobrancas/gerar", data={
            "academia_id": ACADEMIA, "mes": "2027-01", "aluno_id": [a3], "plano_id": plano, "dia_vencimento": 10})
        cur.execute("SELECT COUNT(*) n FROM mensalidade_aluno WHERE aluno_id = %s", (a3,))
        checar("sem Repetir até gera só um mês", cur.fetchone()["n"] == 1)
    finally:
        try:
            painel._get_academia_id, modulos.tem_financeiro = orig
        except NameError:
            pass
        limpar(cur)
        cur.close()
        c.close()

    from blueprints.financeiro.painel import _meses_disponiveis
    print("  (meses de dez/2026 →", [m["chave"] for m in _meses_disponiveis(2027, 1, 4)], ")")
    if falhas:
        print(f"\n{len(falhas)} falha(s)")
        sys.exit(1)
    print("\nOK")


if __name__ == "__main__":
    main()


def test_cobrancas_gerar_periodo():
    main()
