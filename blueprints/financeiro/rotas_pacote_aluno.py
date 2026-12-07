"""Pacote do aluno: troca de pacote, vencimento e cancelamento (com prévias).
Mesmo blueprint do financeiro."""
from flask import request, redirect, url_for, flash, jsonify, current_app
from flask_login import login_required
from datetime import date
from config import get_db_connection
from utils.alunos_academias import aluno_vinculado_a_academia

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    ESCOPOS_TROCA_PACOTE, _aplicar_troca_na_mensalidade, _get_academia_id,
    _get_academias_ids, _pacote_atual_do_aluno, _plano_para_troca, _proporcional, _reais,
    _tem_coluna, _ultimo_dia_do_mes, _venc_no_dia, bp_financeiro,
)


def _simular_mudanca_vencimento(cur, aluno_id, ids_acad, novo_dia, cobrar_proporcional):
    """Monta o que a mudança de vencimento vai fazer, sem gravar nada.

    Serve à prévia do modal e à gravação, para os dois falarem o mesmo número.
    Retorna dict com: dia_atual, dias_extras, proporcional, `alteradas`
    (cobranças que mudam de data) e `criar` (mensalidade a lançar quando o
    aluno está com tudo pago e há proporcional a cobrar).
    """
    hoje = date.today()
    novo_dia = max(1, min(31, int(novo_dia)))
    tem_ajuste = _tem_coluna(cur, "mensalidade_aluno", "ajuste_proporcional")
    col_ajuste = "COALESCE(ma.ajuste_proporcional, 0)" if tem_ajuste else "0"
    ph = ",".join(["%s"] * len(ids_acad))

    cur.execute(
        f"""SELECT ma.id, ma.mensalidade_id, ma.turma_id, ma.valor, ma.valor_original,
                   ma.desconto_aplicado, ma.status, ma.data_vencimento,
                   {col_ajuste} AS ajuste_proporcional,
                   m.id_academia, m.nome AS plano_nome
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            WHERE ma.aluno_id = %s AND m.id_academia IN ({ph}) AND ma.status <> 'cancelado'
            ORDER BY ma.data_vencimento ASC, ma.id ASC""",
        (aluno_id,) + tuple(ids_acad),
    )
    linhas = [r for r in (cur.fetchall() or []) if r.get("data_vencimento")]
    abertas = [r for r in linhas if (r.get("status") or "").lower() in ("pendente", "atrasado")]

    dia_salvo = None
    if _tem_coluna(cur, "alunos", "dia_vencimento"):
        cur.execute("SELECT dia_vencimento FROM alunos WHERE id = %s", (aluno_id,))
        reg = cur.fetchone() or {}
        dia_salvo = reg.get("dia_vencimento")

    # O vencimento vigente é o das cobranças, não o que está salvo: é por ele
    # que o aluno paga hoje. O dia salvo só entra quando não há cobrança alguma.
    if abertas:
        dia_atual = abertas[0]["data_vencimento"].day
    elif linhas:
        dia_atual = linhas[-1]["data_vencimento"].day
    else:
        dia_atual = int(dia_salvo) if dia_salvo else None

    dias_extras = (novo_dia - dia_atual) if dia_atual else 0
    adiando = dias_extras > 0

    plano = {
        "dia_atual": dia_atual,
        "novo_dia": novo_dia,
        "dias_extras": max(dias_extras, 0),
        "adiando": adiando,
        "cobrar_proporcional": bool(cobrar_proporcional) and adiando,
        "tem_coluna_ajuste": tem_ajuste,
        "valor_mensal": 0.0,
        "proporcional": 0.0,
        "alteradas": [],
        "criar": None,
        "aviso": "",
    }

    # Alvo do proporcional: a primeira cobrança que ainda vai vencer. Jogar os
    # dias extras numa parcela atrasada de meses atrás só embaralharia a dívida.
    novas_datas = {r["id"]: _venc_no_dia(r["data_vencimento"], novo_dia) for r in abertas}
    alvo = next((r for r in abertas if novas_datas[r["id"]] >= hoje), abertas[-1] if abertas else None)

    for r in abertas:
        nova_data = novas_datas[r["id"]]
        item = {
            "id": r["id"],
            "plano_nome": r.get("plano_nome") or "",
            "data_antiga": r["data_vencimento"],
            "data_nova": nova_data,
            "status": "atrasado" if nova_data < hoje else "pendente",
            "valor_antigo": float(r.get("valor") or 0),
            "valor_novo": float(r.get("valor") or 0),
            "ajuste": None,
            "dias": 0,
        }
        if alvo is not None and r["id"] == alvo["id"] and plano["cobrar_proporcional"]:
            # Desconta o ajuste anterior antes de recalcular: mudar o vencimento
            # duas vezes troca o proporcional, não empilha um sobre o outro.
            mensal = float(r.get("valor") or 0) - float(r.get("ajuste_proporcional") or 0)
            valor_prop = _proporcional(mensal, dias_extras)
            item["valor_novo"] = round(mensal + valor_prop, 2)
            item["ajuste"] = valor_prop
            item["dias"] = dias_extras
            plano["valor_mensal"] = round(mensal, 2)
            plano["proporcional"] = valor_prop
        plano["alteradas"].append(item)

    # Tudo pago e ainda assim há dias a cobrar: não existe parcela em aberto
    # para receber o proporcional, então a próxima mensalidade é antecipada já
    # com o novo vencimento e os dias extras somados.
    if not abertas and plano["cobrar_proporcional"] and linhas:
        modelo = linhas[-1]
        ref = modelo["data_vencimento"]
        ocupados = {(r["data_vencimento"].year, r["data_vencimento"].month)
                    for r in linhas if r["mensalidade_id"] == modelo["mensalidade_id"]}
        ano, mes = ref.year, ref.month
        alvo_mes = None
        for _ in range(12):
            mes += 1
            if mes > 12:
                mes, ano = 1, ano + 1
            if (ano, mes) not in ocupados:
                alvo_mes = (ano, mes)
                break
        if alvo_mes:
            ano, mes = alvo_mes
            venc = date(ano, mes, min(novo_dia, _ultimo_dia_do_mes(ano, mes)))
            mensal = float(modelo.get("valor") or 0) - float(modelo.get("ajuste_proporcional") or 0)
            valor_prop = _proporcional(mensal, dias_extras)
            plano["valor_mensal"] = round(mensal, 2)
            plano["proporcional"] = valor_prop
            plano["criar"] = {
                "mensalidade_id": modelo["mensalidade_id"],
                "turma_id": modelo.get("turma_id"),
                "id_academia": modelo.get("id_academia"),
                "plano_nome": modelo.get("plano_nome") or "",
                "data_vencimento": venc,
                "valor_mensal": round(mensal, 2),
                "valor": round(mensal + valor_prop, 2),
                "ajuste": valor_prop,
                "dias": dias_extras,
            }
    elif not abertas and plano["cobrar_proporcional"] and not linhas:
        plano["aviso"] = ("Aluno sem nenhuma cobrança lançada: não há proporcional a cobrar. "
                          "O novo dia passa a valer na próxima geração de mensalidades.")
    elif not abertas and not plano["cobrar_proporcional"]:
        plano["aviso"] = ("Nenhuma cobrança em aberto: o novo dia passa a valer "
                          "na próxima geração de mensalidades.")

    return plano


def _simular_troca_pacote(cur, aluno_id, ids_acad, plano_id, escopo):
    """Monta o que a troca de pacote vai fazer, sem gravar nada.

    `escopo` decide o alcance nas cobranças já lançadas:
      proximos — nenhuma muda; o pacote novo entra na geração do mês seguinte.
      avencer  — converte as em aberto que ainda não venceram.
      todas    — converte também as atrasadas, repreçando meses já consumidos.
    O padrão é `avencer`: mexer no que já venceu reescreve o preço de um mês em
    que o aluno treinou no plano antigo, e isso tem que ser escolha explícita.
    Retorna (plano_dict, erro).
    """
    if escopo not in ESCOPOS_TROCA_PACOTE:
        escopo = "avencer"
    plano = _plano_para_troca(cur, plano_id, ids_acad)
    if not plano:
        return None, "Pacote inválido ou inativo para esta academia."

    hoje = date.today()
    atual_id, atual_nome = _pacote_atual_do_aluno(cur, aluno_id, ids_acad)
    tem_aj = _tem_coluna(cur, "mensalidade_aluno", "ajuste_proporcional")
    col_dias = "COALESCE(ma.ajuste_proporcional_dias, 0)" if tem_aj else "0"
    col_aj = "COALESCE(ma.ajuste_proporcional, 0)" if tem_aj else "0"
    ph = ",".join(["%s"] * len(ids_acad)) if ids_acad else "NULL"
    cur.execute(
        f"""SELECT ma.id, ma.mensalidade_id, ma.valor, ma.valor_original, ma.desconto_aplicado,
                   ma.data_vencimento, ma.status,
                   {col_dias} AS ajuste_proporcional_dias, {col_aj} AS ajuste_proporcional,
                   m.nome AS plano_nome
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            WHERE ma.aluno_id = %s AND ma.status IN ('pendente', 'atrasado')
              AND m.id_academia IN ({ph})
            ORDER BY ma.data_vencimento ASC, ma.id ASC""",
        (aluno_id,) + tuple(ids_acad),
    )
    abertas = [r for r in (cur.fetchall() or []) if r.get("data_vencimento")]

    alteradas = []
    if escopo != "proximos":
        for r in abertas:
            if r["mensalidade_id"] == plano["id"]:
                continue
            vencida = r["data_vencimento"] < hoje
            if escopo == "avencer" and vencida:
                continue
            antes = float(r.get("valor") or 0)
            # O nome do plano é lido antes: a conversão sobrescreve `plano_nome`
            # com o do pacote novo.
            antes_nome = r.get("plano_nome") or ""
            _aplicar_troca_na_mensalidade(r, None, plano)
            alteradas.append({
                "id": r["id"],
                "data_vencimento": r["data_vencimento"],
                "vencida": vencida,
                "plano_antigo": antes_nome,
                "valor_antigo": round(antes, 2),
                "valor_novo": round(float(r["valor"]), 2),
                "valor_original": round(float(r["valor_original"]), 2),
                "desconto": round(float(r["desconto_aplicado"]), 2),
                "ajuste": round(float(r.get("ajuste_proporcional") or 0), 2),
                "ajuste_dias": int(r.get("ajuste_proporcional_dias") or 0),
            })

    plano["_atual_id"] = atual_id
    plano["_atual_nome"] = atual_nome
    plano["_escopo"] = escopo
    plano["_alteradas"] = alteradas
    plano["_abertas"] = len(abertas)
    plano["_atrasadas_fora"] = sum(
        1 for r in abertas
        if escopo == "avencer" and r["data_vencimento"] < hoje and r["mensalidade_id"] != plano["id"]
    )
    plano["_tem_coluna_ajuste"] = tem_aj
    return plano, None


@bp_financeiro.route("/aluno/<int:aluno_id>/pacote/previa", methods=["GET"])
@login_required
def previa_trocar_pacote(aluno_id):
    """Prévia em JSON da troca de pacote (alimenta o modal da ficha)."""
    ids = _get_academias_ids()
    if not ids:
        return jsonify({"ok": False, "msg": "Sem academia no contexto."}), 403
    plano_id = request.args.get("plano_id", type=int)
    if not plano_id:
        return jsonify({"ok": False, "msg": "Escolha o pacote."}), 400
    escopo = (request.args.get("escopo") or "avencer").strip().lower()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if not any(aluno_vinculado_a_academia(cur, aluno_id, aid) for aid in ids):
            return jsonify({"ok": False, "msg": "Aluno fora das suas academias."}), 403
        p, erro = _simular_troca_pacote(cur, aluno_id, ids, plano_id, escopo)
        if erro:
            return jsonify({"ok": False, "msg": erro}), 400
        return jsonify({
            "ok": True,
            "pacote_atual": {"id": p["_atual_id"], "nome": p["_atual_nome"]},
            "pacote_novo": {"id": p["id"], "nome": p.get("nome"), "valor": float(p.get("valor") or 0)},
            "escopo": p["_escopo"],
            "abertas": p["_abertas"],
            "atrasadas_fora": p["_atrasadas_fora"],
            "mesmo_pacote": p["_atual_id"] == p["id"],
            "cobrancas": [
                {
                    "vencimento": i["data_vencimento"].strftime("%d/%m/%Y"),
                    "vencida": i["vencida"],
                    "valor_antigo": i["valor_antigo"],
                    "valor_novo": i["valor_novo"],
                    "ajuste": i["ajuste"],
                    "ajuste_dias": i["ajuste_dias"],
                }
                for i in p["_alteradas"]
            ],
        })
    except Exception:
        current_app.logger.exception("financeiro.previa_trocar_pacote")
        return jsonify({"ok": False, "msg": "Não foi possível calcular a prévia."}), 500
    finally:
        cur.close()
        conn.close()


@bp_financeiro.route("/aluno/<int:aluno_id>/trocar-pacote", methods=["POST"])
@login_required
def trocar_pacote_aluno(aluno_id):
    """Troca o pacote (plano) do aluno, com alcance escolhido no balcão.

    O pacote novo sempre vira o padrão do aluno — é ele que a geração mensal
    passa a usar. O que se escolhe é quanto do que já foi lançado acompanha:
    nada, só o que ainda não venceu, ou tudo (inclusive atrasadas). Cobrança
    paga é histórico e nunca é tocada.
    """
    ids = _get_academias_ids()
    voltar = (request.form.get("voltar") or "").strip()
    destino = (
        voltar
        if voltar.startswith("/") and "//" not in voltar
        else url_for("alunos.ficha_aluno", aluno_id=aluno_id)
    )
    if not ids:
        flash("Sem permissão.", "danger")
        return redirect(destino)

    plano_id = request.form.get("plano_id", type=int)
    if not plano_id:
        flash("Escolha o pacote.", "danger")
        return redirect(destino)
    escopo = (request.form.get("escopo") or "avencer").strip().lower()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if not any(aluno_vinculado_a_academia(cur, aluno_id, aid) for aid in ids):
            flash("Aluno não encontrado nas suas academias.", "danger")
            return redirect(destino)

        p, erro = _simular_troca_pacote(cur, aluno_id, ids, plano_id, escopo)
        if erro:
            flash(erro, "danger")
            return redirect(destino)

        for i in p["_alteradas"]:
            if p["_tem_coluna_ajuste"]:
                cur.execute(
                    """UPDATE mensalidade_aluno
                       SET mensalidade_id = %s, valor_original = %s, desconto_aplicado = %s,
                           valor = %s, ajuste_proporcional = %s
                       WHERE id = %s""",
                    (p["id"], i["valor_original"], i["desconto"], i["valor_novo"], i["ajuste"], i["id"]),
                )
            else:
                cur.execute(
                    """UPDATE mensalidade_aluno
                       SET mensalidade_id = %s, valor_original = %s, desconto_aplicado = %s, valor = %s
                       WHERE id = %s""",
                    (p["id"], i["valor_original"], i["desconto"], i["valor_novo"], i["id"]),
                )

        if _tem_coluna(cur, "alunos", "plano_mensalidade_id"):
            cur.execute("UPDATE alunos SET plano_mensalidade_id = %s WHERE id = %s", (p["id"], aluno_id))
        conn.commit()

        partes = [f'Pacote alterado para "{p.get("nome")}" ({_reais(p.get("valor"))}).']
        n = len(p["_alteradas"])
        if n:
            partes.append(f"{n} cobrança{'s' if n != 1 else ''} em aberto reprecificada{'s' if n != 1 else ''}.")
        else:
            partes.append("Nenhuma cobrança já lançada foi alterada.")
        if p["_atrasadas_fora"]:
            partes.append(
                f"{p['_atrasadas_fora']} atrasada(s) mantida(s) no pacote antigo — "
                "são meses já treinados no plano anterior."
            )
        partes.append("As próximas mensalidades já nascem no pacote novo.")
        flash(" ".join(partes), "success")
    except Exception:
        conn.rollback()
        current_app.logger.exception("financeiro.trocar_pacote_aluno")
        flash("Não foi possível trocar o pacote.", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(destino)


@bp_financeiro.route("/aluno/<int:aluno_id>/vencimento/previa", methods=["GET"])
@login_required
def previa_alterar_vencimento(aluno_id):
    """Prévia em JSON do que a mudança de vencimento vai fazer (alimenta o modal)."""
    ids = _get_academias_ids()
    if not ids:
        return jsonify({"ok": False, "msg": "Sem academia no contexto."}), 403

    novo_dia = request.args.get("dia_vencimento", type=int)
    if not novo_dia or not (1 <= novo_dia <= 31):
        return jsonify({"ok": False, "msg": "Informe um dia entre 1 e 31."}), 400
    cobrar = (request.args.get("cobrar_proporcional") or "1") in ("1", "on", "true")

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if not any(aluno_vinculado_a_academia(cur, aluno_id, aid) for aid in ids):
            return jsonify({"ok": False, "msg": "Aluno fora das suas academias."}), 403

        p = _simular_mudanca_vencimento(cur, aluno_id, ids, novo_dia, cobrar)
        criar = p.get("criar")
        return jsonify({
            "ok": True,
            "dia_atual": p["dia_atual"],
            "novo_dia": p["novo_dia"],
            "adiando": p["adiando"],
            "dias_extras": p["dias_extras"],
            "valor_mensal": p["valor_mensal"],
            "proporcional": p["proporcional"],
            "aviso": p["aviso"],
            "cobrancas": [
                {
                    "plano": i["plano_nome"],
                    "de": i["data_antiga"].strftime("%d/%m/%Y"),
                    "para": i["data_nova"].strftime("%d/%m/%Y"),
                    "valor_antigo": i["valor_antigo"],
                    "valor_novo": i["valor_novo"],
                    "proporcional": i["ajuste"] or 0,
                }
                for i in p["alteradas"]
            ],
            "criar": ({
                "plano": criar["plano_nome"],
                "vencimento": criar["data_vencimento"].strftime("%d/%m/%Y"),
                "valor_mensal": criar["valor_mensal"],
                "proporcional": criar["ajuste"],
                "valor": criar["valor"],
            } if criar else None),
        })
    except Exception:
        current_app.logger.exception("financeiro.previa_alterar_vencimento")
        return jsonify({"ok": False, "msg": "Não foi possível calcular a prévia."}), 500
    finally:
        cur.close()
        conn.close()


@bp_financeiro.route("/aluno/<int:aluno_id>/alterar-vencimento", methods=["POST"])
@login_required
def alterar_vencimento_aluno(aluno_id):
    """Muda o dia de vencimento do aluno, com opção de cobrar o período proporcional.

    Adiar o vencimento dá dias de aula que ninguém pagou — marcando
    `cobrar_proporcional`, esses dias entram na própria mensalidade a preço de
    dia (valor ÷ 30). Antecipar não devolve nada: o valor segue o mesmo, como
    pediram no balcão. Cobrança paga é histórico e não é tocada.
    """
    ids = _get_academias_ids()
    voltar = (request.form.get("voltar") or "").strip()
    destino = (
        voltar
        if voltar.startswith("/") and "//" not in voltar
        else url_for("alunos.ficha_aluno", aluno_id=aluno_id)
    )
    if not ids:
        flash("Sem permissão.", "danger")
        return redirect(destino)

    novo_dia = request.form.get("dia_vencimento", type=int)
    if not novo_dia or not (1 <= novo_dia <= 31):
        flash("Informe um dia de vencimento entre 1 e 31.", "danger")
        return redirect(destino)
    cobrar = (request.form.get("cobrar_proporcional") or "") in ("1", "on", "true")

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if not any(aluno_vinculado_a_academia(cur, aluno_id, aid) for aid in ids):
            flash("Aluno não encontrado nas suas academias.", "danger")
            return redirect(destino)

        p = _simular_mudanca_vencimento(cur, aluno_id, ids, novo_dia, cobrar)
        if p["dia_atual"] == novo_dia and not p["alteradas"]:
            flash(f"O vencimento já é no dia {novo_dia}.", "info")
            return redirect(destino)

        tem_ajuste = p["tem_coluna_ajuste"]
        for item in p["alteradas"]:
            if item["ajuste"] is not None and tem_ajuste:
                cur.execute(
                    """UPDATE mensalidade_aluno
                       SET data_vencimento = %s, status = %s, valor = %s,
                           ajuste_proporcional = %s, ajuste_proporcional_dias = %s
                       WHERE id = %s""",
                    (item["data_nova"], item["status"], item["valor_novo"],
                     item["ajuste"], item["dias"], item["id"]),
                )
            elif item["ajuste"] is not None:
                cur.execute(
                    "UPDATE mensalidade_aluno SET data_vencimento = %s, status = %s, valor = %s WHERE id = %s",
                    (item["data_nova"], item["status"], item["valor_novo"], item["id"]),
                )
            else:
                cur.execute(
                    "UPDATE mensalidade_aluno SET data_vencimento = %s, status = %s WHERE id = %s",
                    (item["data_nova"], item["status"], item["id"]),
                )

        criada = p.get("criar")
        if criada:
            colunas = ["mensalidade_id", "aluno_id", "data_vencimento", "valor",
                       "status", "status_pagamento", "observacoes"]
            valores = [criada["mensalidade_id"], aluno_id, criada["data_vencimento"],
                       criada["valor"], "pendente", "pendente",
                       f"Inclui {criada['dias']} dia(s) proporcionais pela mudança do vencimento "
                       f"do dia {p['dia_atual']} para o dia {novo_dia}."]
            if criada.get("turma_id"):
                colunas.insert(2, "turma_id")
                valores.insert(2, criada["turma_id"])
            if tem_ajuste:
                colunas += ["ajuste_proporcional", "ajuste_proporcional_dias"]
                valores += [criada["ajuste"], criada["dias"]]
            cur.execute(
                f"INSERT INTO mensalidade_aluno ({', '.join(colunas)}) "
                f"VALUES ({', '.join(['%s'] * len(colunas))})",
                tuple(valores),
            )

        if _tem_coluna(cur, "alunos", "dia_vencimento"):
            cur.execute("UPDATE alunos SET dia_vencimento = %s WHERE id = %s", (novo_dia, aluno_id))

        conn.commit()

        partes = [f"Vencimento do aluno alterado para o dia {novo_dia}."]
        if p["alteradas"]:
            n = len(p["alteradas"])
            partes.append(f"{n} cobrança{'s' if n != 1 else ''} em aberto remarcada{'s' if n != 1 else ''}.")
        if p["proporcional"] > 0:
            if criada:
                onde = f"lançado na mensalidade de {criada['data_vencimento'].strftime('%m/%Y')}"
            else:
                alvo = next(i for i in p["alteradas"] if i["ajuste"] is not None)
                onde = f"somado à mensalidade de {alvo['data_nova'].strftime('%d/%m/%Y')}"
            partes.append(f"Proporcional de {p['dias_extras']} dia(s): {_reais(p['proporcional'])} — {onde}.")
        elif p["adiando"] and not cobrar:
            partes.append("Sem cobrança proporcional (opção não marcada).")
        elif not p["adiando"] and p["dia_atual"]:
            partes.append("Vencimento antecipado: o valor das cobranças segue o mesmo.")
        if p["aviso"]:
            partes.append(p["aviso"])
        flash(" ".join(partes), "success")
    except Exception:
        conn.rollback()
        current_app.logger.exception("financeiro.alterar_vencimento_aluno")
        flash("Não foi possível alterar o vencimento.", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(destino)


@bp_financeiro.route("/aluno/<int:aluno_id>/cancelar-pacote", methods=["POST"])
@login_required
def cancelar_pacote_aluno(aluno_id):
    """Cancela as cobranças em aberto de um plano do aluno, liberando outro.

    O sistema recusa gerar um pacote quando o aluno já tem cobrança na mesma
    competência. Sem uma forma de desfazer, trocar de plano ficava impossível.
    Cobranças já pagas não são tocadas: elas são histórico.
    """
    academia_id = _get_academia_id()
    ids = _get_academias_ids()
    plano_id = request.form.get("plano_id", type=int)
    voltar = (request.form.get("voltar") or "").strip()
    destino = (
        voltar
        if voltar.startswith("/") and "//" not in voltar
        else url_for("alunos.ficha_aluno", aluno_id=aluno_id)
    )
    if not ids:
        flash("Sem permissão.", "danger")
        return redirect(destino)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        ph = ",".join(["%s"] * len(ids))
        filtro_plano = "AND ma.mensalidade_id = %s" if plano_id else ""
        params = [aluno_id] + list(ids) + ([plano_id] if plano_id else [])
        cur.execute(
            f"""SELECT ma.id, m.nome AS plano_nome
                FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                WHERE ma.aluno_id = %s AND m.id_academia IN ({ph}) {filtro_plano}
                  AND ma.status IN ('pendente', 'atrasado')""",
            tuple(params),
        )
        alvos = cur.fetchall() or []
        if not alvos:
            flash("Este aluno não tem cobrança em aberto para cancelar.", "warning")
            return redirect(destino)

        ids_alvo = [int(r["id"]) for r in alvos]
        ph_alvo = ",".join(["%s"] * len(ids_alvo))
        cur.execute(
            f"UPDATE mensalidade_aluno SET status = 'cancelado' WHERE id IN ({ph_alvo})",
            tuple(ids_alvo),
        )
        conn.commit()
        nome_plano = (alvos[0].get("plano_nome") or "").strip()
        flash(
            f"{len(ids_alvo)} cobrança{'s' if len(ids_alvo) != 1 else ''} em aberto"
            + (f" do plano {nome_plano}" if plano_id and nome_plano else "")
            + " cancelada" + ("s" if len(ids_alvo) != 1 else "")
            + ". Já é possível contratar outro pacote.",
            "success",
        )
    except Exception:
        conn.rollback()
        current_app.logger.exception("financeiro.cancelar_pacote_aluno")
        flash("Não foi possível cancelar o pacote.", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(destino)
