# -*- coding: utf-8 -*-
"""Cancelar só um mês: as outras mensalidades ficam, a cobrança da família é
refeita sem ele e o cancelamento vai para a auditoria.

Academia fictícia (-9913) criada e apagada pelo próprio teste.

Uso:  .venv/bin/python -m pytest tests/test_cancelar_mes.py -q
"""
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: E402
from config import get_db_connection  # noqa: E402

A, USUARIO = -9913, 3


def _limpar(cur):
    cur.execute("DELETE FROM fin_auditoria WHERE id_academia = %s", (A,))
    cur.execute("""DELETE i FROM cobranca_grupo_item i JOIN cobranca_grupo g ON g.id = i.grupo_id
                   WHERE g.id_academia = %s""", (A,))
    cur.execute("DELETE FROM cobranca_grupo WHERE id_academia = %s", (A,))
    cur.execute("DELETE FROM familia_cobranca WHERE id_academia = %s", (A,))
    cur.execute("""DELETE ma FROM mensalidade_aluno ma JOIN mensalidades m ON m.id = ma.mensalidade_id
                   WHERE m.id_academia = %s""", (A,))
    cur.execute("DELETE FROM mensalidades WHERE id_academia = %s", (A,))
    cur.execute("DELETE FROM alunos WHERE id_academia = %s", (A,))
    cur.execute("DELETE FROM roles_usuario WHERE academia_id = %s", (A,))
    cur.execute("DELETE FROM usuarios_academias WHERE academia_id = %s", (A,))
    cur.execute("DELETE FROM academias WHERE id = %s", (A,))


@pytest.fixture
def base():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        _limpar(cur)
        cur.execute("INSERT INTO academias (id, nome) VALUES (%s, 'ZZ Cancelar mês')", (A,))
        cur.execute("INSERT INTO usuarios_academias (usuario_id, academia_id, gestor_principal) VALUES (%s, %s, 1)", (USUARIO, A))
        cur.execute("""INSERT INTO roles_usuario (usuario_id, role_id, academia_id)
                       SELECT %s, id, %s FROM roles WHERE chave = 'gestor_academia'""", (USUARIO, A))
        cur.execute("INSERT INTO mensalidades (nome, valor, id_academia, ativo) VALUES ('Plano', 30, %s, 1)", (A,))
        plano = cur.lastrowid
        alunos, mens = [], {}
        for nome in ("Irmão A", "Irmão B"):
            cur.execute("INSERT INTO alunos (nome, id_academia) VALUES (%s, %s)", (nome, A))
            alunos.append(cur.lastrowid)
        for mes in (11, 12):
            for al in alunos:
                cur.execute("""INSERT INTO mensalidade_aluno (mensalidade_id, aluno_id, data_vencimento, valor, status)
                               VALUES (%s, %s, %s, 30, 'pendente')""", (plano, al, date(2026, mes, 10)))
                mens[(al, mes)] = cur.lastrowid
        cur.execute("""INSERT INTO familia_cobranca (id_academia, responsavel_cpf, responsavel_nome, ativo)
                       VALUES (%s, '00000000191', 'Resp', 1)""", (A,))
        fam = cur.lastrowid
        cur.execute("""INSERT INTO cobranca_grupo (familia_id, id_academia, competencia, data_vencimento,
                                                   valor_total, status, link)
                       VALUES (%s, %s, '2026-12-01', '2026-12-10', 60, 'pendente', 'https://pag.example/x')""",
                    (fam, A))
        grupo = cur.lastrowid
        for al in alunos:
            cur.execute("""INSERT INTO cobranca_grupo_item (grupo_id, mensalidade_aluno_id, aluno_id, valor,
                                                            origem, registro_id)
                           VALUES (%s, %s, %s, 30, 'mensalidade', %s)""",
                        (grupo, mens[(al, 12)], al, mens[(al, 12)]))
        conn.commit()
        app.config["WTF_CSRF_ENABLED"] = False
        cli = app.test_client()
        with cli.session_transaction() as s:
            s["_user_id"] = str(USUARIO)
            s["_fresh"] = True
            s["modo_painel"] = "academia"
            s["academia_gerenciamento_id"] = A
        yield conn, cur, cli, alunos, mens, grupo
    finally:
        conn.rollback()
        _limpar(cur)
        conn.commit()
        conn.close()


def test_ficha_tem_cancelar_o_mes(base):
    conn, cur, cli, alunos, mens, grupo = base
    h = cli.get(f"/alunos/ficha/{alunos[0]}").get_data(as_text=True)
    assert "Cancelar só a mensalidade de 11/2026" in h
    assert "Cancelar só a mensalidade de 12/2026" in h


def test_cancela_um_mes_e_refaz_a_familia(base):
    conn, cur, cli, alunos, mens, grupo = base
    alvo = mens[(alunos[0], 12)]
    h = cli.post("/financeiro/mensalidades/cancelar-cobranca", follow_redirects=True,
                 data={"tipo": "mensalidade_aluno", "registro_id": alvo,
                       "next": f"/alunos/ficha/{alunos[0]}"}).get_data(as_text=True)
    assert "Reemita o link" in h
    conn.commit()

    cur.execute("SELECT id, status FROM mensalidade_aluno WHERE id IN (%s, %s, %s)",
                (alvo, mens[(alunos[0], 11)], mens[(alunos[1], 12)]))
    st = {r["id"]: r["status"] for r in cur.fetchall()}
    assert st[alvo] == "cancelado"
    assert st[mens[(alunos[0], 11)]] == "pendente"          # o outro mês fica
    assert st[mens[(alunos[1], 12)]] == "pendente"          # o irmão fica

    cur.execute("SELECT valor_total, status FROM cobranca_grupo WHERE id = %s", (grupo,))
    g = cur.fetchone()
    assert float(g["valor_total"]) == 30 and g["status"] == "pendente"
    cur.execute("SELECT COUNT(*) n FROM cobranca_grupo_item WHERE grupo_id = %s", (grupo,))
    assert cur.fetchone()["n"] == 1

    cur.execute("""SELECT acao FROM fin_auditoria WHERE id_academia = %s
                   AND entidade = 'mensalidade_aluno' AND entidade_id = %s""", (A, alvo))
    assert cur.fetchone()["acao"] == "cancelamento"

    # Cancelando o último item, a cobrança da família é cancelada.
    cli.post("/financeiro/mensalidades/cancelar-cobranca",
             data={"tipo": "mensalidade_aluno", "registro_id": mens[(alunos[1], 12)]})
    conn.commit()
    cur.execute("SELECT status FROM cobranca_grupo WHERE id = %s", (grupo,))
    assert cur.fetchone()["status"] == "cancelado"
