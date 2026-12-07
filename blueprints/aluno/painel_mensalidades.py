"""Painel do aluno: mensalidades e pagamento (próprio e da família).
Mesmo blueprint (painel_aluno)."""
from flask import render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from config import get_db_connection
from datetime import datetime, date

from .painel import (  # noqa: F401  (compartilhado com painel.py)
    _aluno_required, bp_painel_aluno,
)


def anexar_pix_academia(registros, id_academia):
    """Põe em cada cobrança em aberto o PIX da academia, com o valor embutido.

    O gateway da academia pode não devolver PIX nenhum — a InfinitePay, por
    exemplo, só entrega o link de checkout. Sem isto o aluno fica só com o
    botão, e quem quer pagar por PIX não tem por onde. Cada cobrança precisa do
    seu próprio código porque o valor entra no payload.
    """
    if not registros or not id_academia:
        return registros
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT nome, cidade, pix_chave, pix_tipo, pix_beneficiario, pix_cidade FROM academias WHERE id=%s",
            (id_academia,),
        )
        ac = cur.fetchone() or {}
    except Exception:
        ac = {}
    finally:
        cur.close()
        conn.close()

    if not (ac.get("pix_chave") or "").strip():
        return registros

    from utils.pix_brcode import montar_brcode, qrcode_base64

    for r in registros:
        r["pix_academia"] = None
        efetivo = (r.get("status_efetivo") or r.get("status") or "").lower()
        if efetivo not in ("pendente", "atrasado"):
            continue
        try:
            valor = float(r.get("valor_final") or r.get("valor_display") or r.get("valor") or 0)
            codigo = montar_brcode(
                ac.get("pix_chave"),
                ac.get("pix_beneficiario") or ac.get("nome"),
                ac.get("pix_cidade") or ac.get("cidade") or "",
                valor,
                tipo=ac.get("pix_tipo"),
            )
            if codigo:
                r["pix_academia"] = {
                    "codigo": codigo,
                    "qrcode": qrcode_base64(codigo),
                    "beneficiario": ac.get("pix_beneficiario") or ac.get("nome"),
                }
        except Exception:
            r["pix_academia"] = None
    return registros


@bp_painel_aluno.route("/mensalidades/<int:registro_id>/pagar")
@login_required
@_aluno_required
def pagar_mensalidade(aluno, registro_id):
    """Leva o aluno à página de pagamento, emitindo a cobrança se faltar.

    Sem isto, mensalidade recém-gerada não mostrava botão de pagar nenhum no
    painel: os botões dependem dos dados do gateway, que só existiam se alguém
    tivesse emitido a cobrança antes. Aqui o token do link curto é criado na
    hora e a página pública cuida da emissão sob demanda.
    """
    from utils.links_curtos import encurtar

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT ma.id, a.id_academia
               FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
               WHERE ma.id = %s AND ma.aluno_id = %s
                 AND ma.status IN ('pendente', 'atrasado')""",
            (registro_id, aluno["id"]),
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()

    if not row:
        flash("Mensalidade não encontrada ou não está em aberto.", "warning")
        return redirect(url_for("painel_aluno.minhas_mensalidades"))

    url = encurtar("mensalidade", registro_id, row.get("id_academia"))
    if not url:
        flash("Não foi possível abrir o pagamento agora. Tente novamente em instantes.", "danger")
        return redirect(url_for("painel_aluno.minhas_mensalidades"))
    return redirect(url)


@bp_painel_aluno.route("/familia/<int:grupo_id>/pagar")
@login_required
@_aluno_required
def pagar_cobranca_familia(aluno, grupo_id):
    """Abre o pagamento da cobrança única da família, emitindo-a se faltar.

    O grupo já guarda link e PIX próprios; quando ainda não foram emitidos, a
    emissão acontece aqui, no clique — mesmo caminho de `pagar_mensalidade`,
    só que para a cobrança que cobre todos os irmãos.
    """
    from utils.cobranca_familia import carregar_grupo, gerar_link

    g = carregar_grupo(grupo_id)
    if not g or not any(i.get("aluno_id") == aluno["id"] for i in (g.get("itens") or [])):
        flash("Cobrança da família não encontrada.", "warning")
        return redirect(url_for("painel_aluno.minhas_mensalidades"))
    if (g.get("status") or "") == "pago":
        flash("Esta cobrança da família já está paga.", "success")
        return redirect(url_for("painel_aluno.minhas_mensalidades"))

    if not (g.get("link") or g.get("copia_cola")):
        ok, msg = gerar_link(grupo_id)
        if not ok:
            flash(msg or "Não foi possível abrir o pagamento agora.", "danger")
            return redirect(url_for("painel_aluno.minhas_mensalidades"))
        g = carregar_grupo(grupo_id) or g

    if g.get("link"):
        return redirect(g["link"])
    # Só PIX copia e cola: a lista já mostra o código no modal da família.
    flash("Cobrança da família emitida — use o PIX abaixo para pagar.", "success")
    return redirect(url_for("painel_aluno.minhas_mensalidades"))


def _calcular_valor_com_juros_multas(ma, hoje=None):
    """Calcula valor ajustado com multa (2% flat ao atrasar) e juros (0,0333%/dia) quando atrasado.
    Retorna (valor_total, valor_original, multa_val, juros_val). multa_val/juros_val são None quando não aplicável.

    Sábado, domingo e feriado nacional não contam como atraso: o vencimento anda
    para o próximo dia útil antes de qualquer conta, como no boleto. Sem isso, quem
    vencia numa sexta-feira já chegava na segunda com multa e três dias de juros
    por um período em que não tinha como pagar.
    """
    hoje = hoje or date.today()
    valor = float(ma.get("valor") or 0)
    if ma.get("status") == "pago" or not ma.get("aplicar_juros_multas") or ma.get("remover_juros"):
        return valor, None, None, None
    try:
        venc = ma.get("data_vencimento")
        if isinstance(venc, str):
            venc = datetime.strptime(venc[:10], "%Y-%m-%d").date()
        if venc >= hoje:
            return valor, None, None, None
    except Exception:
        return valor, None, None, None
    try:
        from utils.dias_uteis import dias_de_atraso
        dias = dias_de_atraso(venc, hoje)
    except Exception:
        # Calendário indisponível: volta à contagem corrida em vez de travar a tela.
        dias = (hoje - venc).days
    if dias <= 0:
        return valor, None, None, None
    # Multa: 2% flat ao atrasar (não por mês)
    pct_multa = float(ma.get("percentual_multa_mes") or 2) / 100
    multa = round(valor * pct_multa, 2)
    # Juros: 0,0333% ao dia (contagem diária), o que está em todos os planos.
    # Só o vazio cai no padrão: plano com juros 0 fica sem juros.
    _pj = ma.get("percentual_juros_dia")
    pct_juros_dia = float(0.0333 if _pj is None else _pj) / 100
    juros = round(valor * pct_juros_dia * dias, 2)
    total = round(valor + multa + juros, 2)
    return total, round(valor, 2), multa, juros


def _status_efetivo_painel(status, data_venc, status_pagamento=None):
    """Pendente_aprovacao -> aguardando_confirmacao. Pendente vencido -> atrasado."""
    if status_pagamento == "pendente_aprovacao":
        return "aguardando_confirmacao"
    if status_pagamento == "pago":
        return "pago"
    if status and status not in ("pendente",):
        return status
    try:
        venc = data_venc if isinstance(data_venc, date) else (date.fromisoformat(str(data_venc)[:10]) if data_venc else None)
        if venc and venc < date.today():
            return "atrasado"
    except Exception:
        pass
    return status or "pendente"


@bp_painel_aluno.route("/mensalidades")
@login_required
@_aluno_required
def minhas_mensalidades(aluno):
    from blueprints.financeiro.routes import _valor_com_desconto

    mes_arg = request.args.get("mes", type=int)
    mes = mes_arg if (mes_arg and 1 <= mes_arg <= 12) else None
    ano_arg = request.args.get("ano", type=int)
    ano = ano_arg if (ano_arg and 2000 <= ano_arg <= 2100) else date.today().year

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE mensalidade_aluno SET status = 'atrasado' WHERE aluno_id = %s AND status = 'pendente' AND data_vencimento < CURDATE()",
            (aluno["id"],),
        )
        conn.commit()
    except Exception:
        conn.rollback()
    cur.close()
    cur = conn.cursor(dictionary=True)
    hoje = date.today()
    id_academia = aluno.get("id_academia")

    if mes:
        where_clause = "ma.aluno_id = %s AND MONTH(ma.data_vencimento) = %s AND YEAR(ma.data_vencimento) = %s AND ma.status != 'cancelado'"
        params = (aluno["id"], mes, ano)
    else:
        where_clause = "ma.aluno_id = %s AND YEAR(ma.data_vencimento) = %s AND ma.status != 'cancelado'"
        params = (aluno["id"], ano)
    try:
        cur.execute(f"""
            SELECT ma.id, ma.mensalidade_id, ma.data_vencimento, ma.data_pagamento, ma.valor, ma.valor_pago, ma.status,
                   ma.status_pagamento, ma.comprovante_url, ma.observacoes,
                   ma.valor_original, ma.desconto_aplicado, ma.id_desconto,
                   COALESCE(ma.remover_juros, 0) AS remover_juros,
                   ma.asaas_tipo, ma.asaas_boleto_url, ma.asaas_pix_qrcode, ma.asaas_pix_copia_cola,
                   m.nome as plano_nome, m.id_academia,
                   COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                   COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                   COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            WHERE {where_clause}
            ORDER BY ma.data_vencimento DESC
            LIMIT 200
        """, params)
        rows = cur.fetchall()
    except Exception:
        try:
            if mes:
                cur.execute("""
                    SELECT ma.id, ma.data_vencimento, ma.data_pagamento, ma.valor, ma.valor_pago, ma.status,
                           ma.observacoes, ma.status_pagamento, ma.comprovante_url,
                           m.nome as plano_nome, m.id_academia
                    FROM mensalidade_aluno ma
                    JOIN mensalidades m ON m.id = ma.mensalidade_id
                    WHERE ma.aluno_id = %s AND MONTH(ma.data_vencimento) = %s AND YEAR(ma.data_vencimento) = %s
                    ORDER BY ma.data_vencimento DESC
                    LIMIT 200
                """, (aluno["id"], mes, ano))
            else:
                cur.execute("""
                    SELECT ma.id, ma.data_vencimento, ma.data_pagamento, ma.valor, ma.valor_pago, ma.status,
                           ma.observacoes, ma.status_pagamento, ma.comprovante_url,
                           m.nome as plano_nome, m.id_academia
                    FROM mensalidade_aluno ma
                    JOIN mensalidades m ON m.id = ma.mensalidade_id
                    WHERE ma.aluno_id = %s AND YEAR(ma.data_vencimento) = %s
                    ORDER BY ma.data_vencimento DESC
                    LIMIT 200
                """, (aluno["id"], ano))
            rows = cur.fetchall()
            for r in rows:
                r.setdefault("remover_juros", 0)
                r.setdefault("aplicar_juros_multas", 0)
                r.setdefault("percentual_multa_mes", 2)
                r.setdefault("percentual_juros_dia", 0.0333)
                r.setdefault("status_pagamento", None)
                r.setdefault("comprovante_url", None)
                r.setdefault("valor_original", None)
                r.setdefault("desconto_aplicado", 0)
                r.setdefault("id_desconto", None)
                r.setdefault("mensalidade_id", None)
                r.setdefault("asaas_tipo", None)
                r.setdefault("asaas_boleto_url", None)
                r.setdefault("asaas_pix_qrcode", None)
                r.setdefault("asaas_pix_copia_cola", None)
        except Exception:
            rows = []

    all_for_contagens = []
    try:
        if mes:
            cur.execute("""
                SELECT ma.id, ma.status, ma.status_pagamento, ma.data_vencimento
                FROM mensalidade_aluno ma
                WHERE ma.aluno_id = %s AND MONTH(ma.data_vencimento) = %s AND YEAR(ma.data_vencimento) = %s AND ma.status != 'cancelado'
            """, (aluno["id"], mes, ano))
        else:
            cur.execute("""
                SELECT ma.id, ma.status, ma.status_pagamento, ma.data_vencimento
                FROM mensalidade_aluno ma
                WHERE ma.aluno_id = %s AND YEAR(ma.data_vencimento) = %s AND ma.status != 'cancelado'
            """, (aluno["id"], ano))
        all_for_contagens = cur.fetchall()
    except Exception:
        pass

    contagens = {"pago": 0, "pendente": 0, "atrasado": 0, "aguardando_confirmacao": 0}
    for r in all_for_contagens:
        se = _status_efetivo_painel(r.get("status"), r.get("data_vencimento"), r.get("status_pagamento"))
        contagens[se] = contagens.get(se, 0) + 1

    mensalidades = []
    for ma in rows:
        valor_display, valor_original, multa_val, juros_val = _calcular_valor_com_juros_multas(ma, hoje)
        ma["valor_display"] = valor_display
        ma["valor_original"] = valor_original
        ma["multa_val"] = multa_val
        ma["juros_val"] = juros_val
        ma["tem_juros"] = (multa_val or 0) + (juros_val or 0) > 0
        ma["status_efetivo"] = _status_efetivo_painel(ma.get("status"), ma.get("data_vencimento"), ma.get("status_pagamento"))
        ma["comentario_informado"] = ma.get("comentario_informado") or ma.get("observacoes")
        id_acad = ma.get("id_academia") or id_academia
        if id_acad:
            vi, vd, vf, desconto_nome = _valor_com_desconto(ma, aluno["id"], id_acad, hoje)
            ma["valor_integral"] = vi
            ma["valor_desconto"] = vd
            ma["valor_final"] = vf
            ma["desconto_nome"] = desconto_nome
            ma["tem_desconto"] = vd > 0
        else:
            ma["valor_integral"] = valor_display
            ma["valor_desconto"] = 0
            ma["valor_final"] = valor_display
            ma["tem_desconto"] = False
        # Já paga: mostra o que entrou de fato. O cálculo de encargos para de
        # rodar quando a mensalidade vira 'pago', então recalcular agora
        # devolveria a mensalidade sem os juros que o aluno realmente pagou.
        _pago = float(ma.get("valor_pago") or 0)
        if _pago > 0 and (ma.get("status") == "pago" or ma.get("status_pagamento") == "pago"):
            ma["acrescimo_pago"] = round(max(_pago - float(ma.get("valor_final") or 0), 0), 2)
            ma["valor_final"] = _pago
            ma["valor_display"] = _pago
        else:
            ma["acrescimo_pago"] = 0.0
        mensalidades.append(ma)

    avulsas = []
    try:
        if mes:
            cur.execute("""
                SELECT id, descricao, valor, data_vencimento, data_pagamento, status,
                       asaas_tipo, asaas_boleto_url, asaas_pix_qrcode, asaas_pix_copia_cola
                FROM cobranca_avulsa
                WHERE aluno_id = %s AND status != 'cancelado'
                AND MONTH(data_vencimento) = %s AND YEAR(data_vencimento) = %s
                ORDER BY data_vencimento DESC
            """, (aluno["id"], mes, ano))
        else:
            cur.execute("""
                SELECT id, descricao, valor, data_vencimento, data_pagamento, status,
                       asaas_tipo, asaas_boleto_url, asaas_pix_qrcode, asaas_pix_copia_cola
                FROM cobranca_avulsa
                WHERE aluno_id = %s AND status != 'cancelado'
                AND YEAR(data_vencimento) = %s
                ORDER BY data_vencimento DESC
            """, (aluno["id"], ano))
        avulsas = cur.fetchall()
    except Exception:
        pass

    cur.close()
    conn.close()

    # Cobrança familiar: as mensalidades dos irmãos são cobradas num link só.
    # Sem isto o responsável via três cobranças abertas e não sabia que pagar
    # uma delas (a do grupo) quitava as três — ou pagava a mesma coisa duas vezes.
    try:
        from utils.cobranca_familia import grupos_das_mensalidades
        _grupos = grupos_das_mensalidades([m.get("id") for m in mensalidades])
    except Exception:
        _grupos = {}
    for m in mensalidades:
        g = _grupos.get(m.get("id"))
        m["grupo"] = g
        if not g:
            continue
        # Nomes dos irmãos cobertos pela mesma cobrança, sem repetir o próprio.
        m["grupo_outros"] = [i.get("aluno_nome") for i in (g.get("itens") or [])
                             if i.get("aluno_id") != aluno["id"]]

    # PIX da academia por cobrança — alternativa ao gateway, com o valor já
    # embutido em cada código.
    anexar_pix_academia(mensalidades, id_academia)
    anexar_pix_academia(avulsas, id_academia)

    return render_template(
        "painel_aluno/minhas_mensalidades.html",
        usuario=current_user,
        aluno=aluno,
        mensalidades=mensalidades,
        avulsas=avulsas,
        contagens=contagens,
        mes=mes,
        ano=ano,
        ano_atual=date.today().year,
    )
