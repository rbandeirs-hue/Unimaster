"""Dashboard clássico e relatórios do financeiro. Mesmo blueprint do financeiro."""
from flask import render_template, request, redirect, url_for, flash
from flask_login import login_required
from datetime import date
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _get_academia_id, _get_academias_for_select, bp_financeiro,
)


@bp_financeiro.route("/dashboard-classico")
@login_required
def dashboard_classico():
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))

    mes_arg = request.args.get("mes")
    mes = int(mes_arg) if (mes_arg and str(mes_arg).isdigit() and 1 <= int(mes_arg) <= 12) else (date.today().month if "mes" not in request.args else None)
    ano = request.args.get("ano", type=int) or date.today().year
    if ano < 2000 or ano > 2100:
        ano = date.today().year

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
        ac = cur.fetchone()
        academia_nome = ac["nome"] if ac else None
    except Exception:
        academia_nome = None

    receitas_mes = despesas_mes = 0.0
    if mes:
        try:
            cur.execute(
                "SELECT COALESCE(SUM(valor), 0) as total FROM receitas WHERE id_academia = %s AND COALESCE(cancelada, 0) = 0 AND MONTH(data) = %s AND YEAR(data) = %s",
                (academia_id, mes, ano),
            )
            receitas_mes = float(cur.fetchone().get("total") or 0)
        except Exception:
            pass
        try:
            cur.execute(
                # Só despesa paga, pela data do pagamento (utils/despesas_pagamento.py).
                """SELECT COALESCE(SUM(l.valor), 0) as total FROM despesas d
                   JOIN fin_lancamentos l ON l.id = d.id_lancamento AND l.status = 'efetivado' AND l.id_estorno IS NULL
                   WHERE d.id_academia = %s AND MONTH(l.data_efetivacao) = %s AND YEAR(l.data_efetivacao) = %s""",
                (academia_id, mes, ano),
            )
            despesas_mes = float(cur.fetchone().get("total") or 0)
        except Exception:
            pass
    else:
        try:
            cur.execute(
                "SELECT COALESCE(SUM(valor), 0) as total FROM receitas WHERE id_academia = %s AND COALESCE(cancelada, 0) = 0 AND YEAR(data) = %s",
                (academia_id, ano),
            )
            receitas_mes = float(cur.fetchone().get("total") or 0)
        except Exception:
            pass
        try:
            cur.execute(
                """SELECT COALESCE(SUM(l.valor), 0) as total FROM despesas d
                   JOIN fin_lancamentos l ON l.id = d.id_lancamento AND l.status = 'efetivado' AND l.id_estorno IS NULL
                   WHERE d.id_academia = %s AND YEAR(l.data_efetivacao) = %s""",
                (academia_id, ano),
            )
            despesas_mes = float(cur.fetchone().get("total") or 0)
        except Exception:
            pass

    # Mensalidades: via mensalidades.id_academia ou alunos.id_academia (fallback)
    msg_geradas = msg_pagas = msg_pendentes = msg_atrasadas = 0
    projecao = 0.0
    hoje = date.today()
    rows = []
    has_mes = mes and 1 <= mes <= 12
    mes_ano_clause = "AND MONTH(ma.data_vencimento) = %s AND YEAR(ma.data_vencimento) = %s" if has_mes else "AND YEAR(ma.data_vencimento) = %s"
    mes_ano_params = (mes, ano) if has_mes else (ano,)
    for q in [
        (f"""
            SELECT ma.status, ma.status_pagamento, ma.valor, ma.data_vencimento
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE (m.id_academia = %s OR (m.id_academia IS NULL AND a.id_academia = %s))
            {mes_ano_clause}
            AND ma.status != 'cancelado'
        """, (academia_id, academia_id) + mes_ano_params),
        (f"""
            SELECT ma.status, ma.valor, ma.data_vencimento
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            WHERE m.id_academia = %s
            {mes_ano_clause}
            AND ma.status != 'cancelado'
        """, (academia_id,) + mes_ano_params),
        (f"""
            SELECT ma.status, ma.valor, ma.data_vencimento
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE a.id_academia = %s
            {mes_ano_clause}
            AND ma.status != 'cancelado'
        """, (academia_id,) + mes_ano_params),
    ]:
        try:
            cur.execute(q[0], q[1])
            rows = cur.fetchall()
            for r in rows:
                r.setdefault("status_pagamento", None)
            break
        except Exception:
            continue
    for r in rows:
        msg_geradas += 1
        val = float(r.get("valor") or 0)
        st = (r.get("status") or "").lower()
        st_pag = (r.get("status_pagamento") or "").lower()
        if st == "pago" or st_pag == "pago":
            msg_pagas += 1
        elif st == "atrasado":
            msg_atrasadas += 1
            projecao += val
        elif st == "pendente":
            venc = r.get("data_vencimento")
            try:
                v = venc if isinstance(venc, date) else (date.fromisoformat(str(venc)[:10]) if venc else None)
                if v and v < hoje:
                    msg_atrasadas += 1
                    projecao += val
                else:
                    msg_pendentes += 1
                    projecao += val
            except Exception:
                msg_pendentes += 1
                projecao += val

    conn.close()

    # Mês selecionado é passado? (para card Projeção: atual/futuro = azul "Mensalidades a receber"; passado = vermelho "Em Atraso")
    hoje = date.today()
    mes_eh_passado = False
    if mes and 1 <= mes <= 12 and ano:
        if ano < hoje.year or (ano == hoje.year and mes < hoje.month):
            mes_eh_passado = True

    return render_template(
        "financeiro/dashboard.html",
        academia_nome=academia_nome,
        receitas_mes=receitas_mes,
        despesas_mes=despesas_mes,
        academia_id=academia_id,
        mes=mes,
        ano=ano,
        ano_atual=date.today().year,
        msg_geradas=msg_geradas,
        msg_pagas=msg_pagas,
        msg_pendentes=msg_pendentes,
        msg_atrasadas=msg_atrasadas,
        projecao=round(projecao, 2),
        mes_eh_passado=mes_eh_passado,
    )


def _dados_relatorio(academia_id, ano, mes):
    """Coleta dados do relatório financeiro do mês: totais, por categoria e inadimplentes."""
    import calendar
    ini = date(ano, mes, 1)
    fim = date(ano, mes, calendar.monthrange(ano, mes)[1])
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    d = {"ano": ano, "mes": mes}
    try:
        cur.execute(
            """SELECT COALESCE(NULLIF(categoria,''),'Sem categoria') cat, COALESCE(SUM(valor),0) total, COUNT(*) qtd
               FROM receitas WHERE id_academia=%s AND (cancelada=0 OR cancelada IS NULL)
                 AND data BETWEEN %s AND %s GROUP BY cat ORDER BY total DESC""",
            (academia_id, ini, fim),
        )
        d["receitas_cat"] = [{"cat": r["cat"], "total": float(r["total"] or 0), "qtd": r["qtd"]} for r in cur.fetchall()]
        cur.execute(
            """SELECT COALESCE(NULLIF(d.categoria,''),'Sem categoria') cat, COALESCE(SUM(l.valor),0) total, COUNT(*) qtd
               FROM despesas d JOIN fin_lancamentos l ON l.id = d.id_lancamento
                AND l.status = 'efetivado' AND l.id_estorno IS NULL
               WHERE d.id_academia=%s AND l.data_efetivacao BETWEEN %s AND %s
               GROUP BY cat ORDER BY total DESC""",
            (academia_id, ini, fim),
        )
        d["despesas_cat"] = [{"cat": r["cat"], "total": float(r["total"] or 0), "qtd": r["qtd"]} for r in cur.fetchall()]
        d["receitas_total"] = sum(r["total"] for r in d["receitas_cat"])
        d["despesas_total"] = sum(x["total"] for x in d["despesas_cat"])
        d["saldo"] = d["receitas_total"] - d["despesas_total"]

        cond = "(ma.status='atrasado' OR (ma.status='pendente' AND ma.data_vencimento < CURDATE()))"
        cur.execute(
            f"""SELECT a.id, a.nome, COUNT(*) qtd, COALESCE(SUM(ma.valor),0) total, MIN(ma.data_vencimento) venc
                FROM mensalidade_aluno ma JOIN alunos a ON a.id=ma.aluno_id
                JOIN mensalidades mp ON mp.id=ma.mensalidade_id
                WHERE mp.id_academia=%s AND {cond}
                GROUP BY a.id, a.nome ORDER BY total DESC""",
            (academia_id,),
        )
        d["inadimplentes"] = cur.fetchall()
        d["inadimplencia_total"] = sum(float(i["total"] or 0) for i in d["inadimplentes"])

        # Recebido por modalidade. O pacote multimodalidade fica numa linha
        # própria, e não rateado: o preço do combo é um só, e dividi-lo entre
        # judô e jiu-jitsu seria inventar um número que ninguém cobrou.
        d["por_modalidade"] = []
        try:
            cur.execute(
                """SELECT ma.mensalidade_id, COALESCE(SUM(COALESCE(ma.valor_pago, ma.valor)),0) total,
                          COUNT(*) qtd
                   FROM mensalidade_aluno ma
                   JOIN mensalidades mp ON mp.id = ma.mensalidade_id
                   WHERE mp.id_academia = %s AND ma.status = 'pago'
                     AND ma.data_pagamento BETWEEN %s AND %s
                   GROUP BY ma.mensalidade_id""",
                (academia_id, ini, fim))
            por_plano = cur.fetchall() or []
            if por_plano:
                ph = ",".join(["%s"] * len(por_plano))
                cur.execute(
                    f"""SELECT mm.mensalidade_id, md.nome
                        FROM mensalidade_modalidade mm
                        JOIN modalidade md ON md.id = mm.modalidade_id
                        WHERE mm.mensalidade_id IN ({ph})
                        ORDER BY mm.principal DESC, md.nome""",
                    tuple(r["mensalidade_id"] for r in por_plano))
                mods = {}
                for r in cur.fetchall() or []:
                    mods.setdefault(r["mensalidade_id"], []).append(r["nome"])

                agrupado = {}
                for r in por_plano:
                    nomes = mods.get(r["mensalidade_id"]) or []
                    if not nomes:
                        rotulo = "Sem modalidade definida"
                    elif len(nomes) == 1:
                        rotulo = nomes[0]
                    else:
                        rotulo = "Pacote: " + " + ".join(nomes)
                    linha = agrupado.setdefault(rotulo, {"modalidade": rotulo,
                                                         "total": 0.0, "qtd": 0})
                    linha["total"] += float(r["total"] or 0)
                    linha["qtd"] += int(r["qtd"] or 0)
                d["por_modalidade"] = sorted(agrupado.values(),
                                             key=lambda x: -x["total"])
        except Exception:
            d["por_modalidade"] = []
    finally:
        cur.close()
        conn.close()
    return d


@bp_financeiro.route("/relatorios")
@login_required
def relatorios():
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    hoje = date.today()
    mes = request.args.get("mes", type=int) or hoje.month
    ano = request.args.get("ano", type=int) or hoje.year
    if not (1 <= mes <= 12):
        mes = hoje.month
    if ano < 2000 or ano > 2100:
        ano = hoje.year
    _academias = _get_academias_for_select()
    rel = _dados_relatorio(academia_id, ano, mes)
    # Nome da academia e data de emissão: só aparecem na versão impressa, que sai
    # sem barra lateral nem cabeçalho do sistema.
    _nome_acad = ""
    try:
        _cn = get_db_connection(); _cc = _cn.cursor()
        _cc.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
        _r = _cc.fetchone()
        _nome_acad = _r[0] if _r else ""
        _cc.close(); _cn.close()
    except Exception:
        _nome_acad = ""
    return render_template(
        "financeiro/relatorios.html",
        rel=rel, academias=_academias, academia_id=academia_id, mes=mes, ano=ano,
        academia_nome=_nome_acad, hoje_br=hoje.strftime("%d/%m/%Y"),
    )


@bp_financeiro.route("/relatorios/export")
@login_required
def relatorios_export():
    from flask import Response
    import csv, io
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    hoje = date.today()
    mes = request.args.get("mes", type=int) or hoje.month
    ano = request.args.get("ano", type=int) or hoje.year
    tipo = (request.args.get("tipo") or "receitas").strip()
    rel = _dados_relatorio(academia_id, ano, mes)

    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    if tipo == "despesas":
        w.writerow(["Categoria", "Qtd", "Total (R$)"])
        for r in rel["despesas_cat"]:
            w.writerow([r["cat"], r["qtd"], f'{r["total"]:.2f}'])
        w.writerow(["TOTAL", "", f'{rel["despesas_total"]:.2f}'])
        nome = f"despesas_{ano}_{mes:02d}.csv"
    elif tipo == "inadimplentes":
        w.writerow(["Aluno", "Cobranças", "Total em atraso (R$)", "Vencimento + antigo"])
        for i in rel["inadimplentes"]:
            venc = i["venc"].strftime("%d/%m/%Y") if i.get("venc") else ""
            w.writerow([i["nome"], i["qtd"], f'{float(i["total"] or 0):.2f}', venc])
        w.writerow(["TOTAL", "", f'{rel["inadimplencia_total"]:.2f}', ""])
        nome = f"inadimplentes_{ano}_{mes:02d}.csv"
    else:
        w.writerow(["Categoria", "Qtd", "Total (R$)"])
        for r in rel["receitas_cat"]:
            w.writerow([r["cat"], r["qtd"], f'{r["total"]:.2f}'])
        w.writerow(["TOTAL", "", f'{rel["receitas_total"]:.2f}'])
        nome = f"receitas_{ano}_{mes:02d}.csv"

    csv_bytes = "﻿" + buf.getvalue()  # BOM p/ acentos no Excel
    return Response(
        csv_bytes,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={nome}"},
    )
