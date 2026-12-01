"""Cancelamento das mensalidades em aberto de um aluno que deixou a academia.

Usado ao inativar o aluno (botão "Desativar", desistência que zera as turmas):
o aluno inativo não pode continuar sendo cobrado pelos meses seguintes.

Regras:
- Só cancela o que está em aberto ('pendente'/'atrasado'). Pago fica como está.
- Só o que vence DEPOIS da data de corte (padrão: hoje). O que já venceu é
  dívida do período em que o aluno treinou e continua cobrado.
- Mensalidade que estava na cobrança única da família sai dela e o total é
  refeito (mesma regra de financeiro.cancelar_cobranca).
- Cada cancelamento vai para a auditoria financeira.

Espera um cursor com dictionary=True e não faz commit.
"""
from datetime import date


def cancelar_mensalidades_futuras(cur, aluno_id, *, a_partir=None, academias=None,
                                  motivo="Aluno inativado", usuario_id=None):
    """Cancela as mensalidades em aberto do aluno com vencimento > ``a_partir``
    (padrão: hoje). ``academias`` restringe às academias dadas; None = todas.

    Retorna (quantidade_cancelada, familias_com_link_a_reemitir).
    """
    corte = a_partir or date.today()
    filtro_acad = ""
    params = [aluno_id, corte]
    if academias:
        filtro_acad = f" AND m.id_academia IN ({','.join(['%s'] * len(academias))})"
        params += list(academias)
    cur.execute(
        f"""SELECT ma.id, ma.valor, ma.status, m.id_academia
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            WHERE ma.aluno_id = %s
              AND ma.status IN ('pendente', 'atrasado')
              AND ma.data_vencimento > %s{filtro_acad}""",
        tuple(params),
    )
    alvos = cur.fetchall() or []
    if not alvos:
        return 0, 0

    ids = [int(r["id"]) for r in alvos]
    ph = ",".join(["%s"] * len(ids))
    cur.execute(f"UPDATE mensalidade_aluno SET status = 'cancelado' WHERE id IN ({ph})", tuple(ids))

    # Cobrança única da família: tira os meses cancelados e refaz o total.
    cur.execute(
        f"""SELECT DISTINCT g.id, g.link FROM cobranca_grupo_item i
            JOIN cobranca_grupo g ON g.id = i.grupo_id AND g.status IN ('pendente', 'atrasado')
            WHERE i.origem = 'mensalidade' AND i.registro_id IN ({ph})""",
        tuple(ids),
    )
    grupos = cur.fetchall() or []
    reemitir = 0
    for g in grupos:
        cur.execute(
            f"DELETE FROM cobranca_grupo_item WHERE grupo_id = %s "
            f"AND origem = 'mensalidade' AND registro_id IN ({ph})",
            (g["id"],) + tuple(ids),
        )
        cur.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(valor), 0) AS total FROM cobranca_grupo_item WHERE grupo_id = %s",
            (g["id"],),
        )
        r = cur.fetchone() or {}
        if r.get("n"):
            cur.execute("UPDATE cobranca_grupo SET valor_total = %s WHERE id = %s", (r["total"], g["id"]))
            if g.get("link"):
                reemitir += 1
        else:
            cur.execute("UPDATE cobranca_grupo SET status = 'cancelado' WHERE id = %s", (g["id"],))

    from utils.financeiro_core import auditar
    for r in alvos:
        auditar(cur, r["id_academia"], "mensalidade_aluno", r["id"], "cancelamento",
                valor_anterior=r["valor"], status_anterior=r["status"], status_novo="cancelado",
                motivo=motivo, usuario_id=usuario_id)
    return len(ids), reemitir
