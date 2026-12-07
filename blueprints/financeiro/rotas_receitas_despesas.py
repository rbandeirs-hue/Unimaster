"""Receitas, despesas e recibo em PDF. Mesmo blueprint do financeiro."""
from flask import render_template, request, redirect, url_for, flash, current_app, abort
from flask_login import login_required, current_user
from datetime import date, timedelta
from config import get_db_connection
from utils.financeiro_core import espelhar_receita

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    RECORRENCIA_FREQUENCIAS, RECORRENCIA_MAX_VEZES, _get_academia_id,
    _get_academias_for_select, _get_academias_ids, _parse_valor, bp_financeiro,
)


@bp_financeiro.route("/receitas")
@login_required
def lista_receitas():
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    mes = request.args.get("mes", date.today().month, type=int)
    ano = request.args.get("ano", date.today().year, type=int)

    receitas = []
    total_mes = 0.0
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        # Sempre tentar buscar os campos id_mensalidade_aluno e id_cobranca_avulsa
        try:
            cur.execute(
                "SELECT id, descricao, valor, data, categoria, id_mensalidade_aluno, id_cobranca_avulsa FROM receitas WHERE id_academia = %s AND MONTH(data) = %s AND YEAR(data) = %s ORDER BY data DESC",
                (academia_id, mes, ano),
            )
            receitas = cur.fetchall()
        except Exception:
            # Se falhar, tentar sem esses campos e depois adicionar como None
            try:
                cur.execute(
                    "SELECT id, descricao, valor, data, categoria FROM receitas WHERE id_academia = %s AND MONTH(data) = %s AND YEAR(data) = %s ORDER BY data DESC",
                    (academia_id, mes, ano),
                )
                receitas = cur.fetchall()
            except Exception:
                receitas = []
        
        # Garantir que todos os registros tenham os campos id_mensalidade_aluno e id_cobranca_avulsa
        # e normalizar valores 0, None, ou string vazia para None
        for r in receitas:
            if "id_mensalidade_aluno" not in r:
                r["id_mensalidade_aluno"] = None
            else:
                # Normalizar: None, 0, '0', '' -> None
                val = r.get("id_mensalidade_aluno")
                if val is None or val == 0 or val == '0' or val == '':
                    r["id_mensalidade_aluno"] = None
                else:
                    r["id_mensalidade_aluno"] = int(val) if val else None
            
            if "id_cobranca_avulsa" not in r:
                r["id_cobranca_avulsa"] = None
            else:
                # Normalizar: None, 0, '0', '' -> None
                val = r.get("id_cobranca_avulsa")
                if val is None or val == 0 or val == '0' or val == '':
                    r["id_cobranca_avulsa"] = None
                else:
                    r["id_cobranca_avulsa"] = int(val) if val else None
        
        total_mes = sum(float(r.get("valor") or 0) for r in receitas)
        conn.close()
    except Exception:
        pass
    return render_template("financeiro/receitas/lista_receitas.html", receitas=receitas, mes=mes, ano=ano, total_mes=total_mes, ano_atual=date.today().year, academia_id=academia_id)


@bp_financeiro.route("/despesas")
@login_required
def lista_despesas():
    from utils import despesas_pagamento as dp
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    mes = request.args.get("mes", date.today().month, type=int)
    ano = request.args.get("ano", date.today().year, type=int)
    if not 1 <= mes <= 12:
        mes = date.today().month
    situacao = request.args.get("situacao") or ""
    if situacao not in ("", "pagas", "a_pagar"):
        situacao = ""
    inicio = date(ano, mes, 1)
    fim = date(ano + (mes == 12), mes % 12 + 1, 1) - timedelta(days=1)

    despesas, contas, formas = [], [], []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        despesas = dp.listar(cur, academia_id, inicio, fim, situacao or None)
        contas, formas = dp.contas_e_formas(cur, academia_id)
    except Exception:
        current_app.logger.exception("lista de despesas")
    finally:
        conn.close()
    total_mes = sum(float(d.get("valor") or 0) for d in despesas)
    total_pago = sum(float(d.get("valor_pago") or 0) for d in despesas if d["paga"])
    total_a_pagar = sum(float(d.get("valor") or 0) for d in despesas if not d["paga"])
    return render_template(
        "financeiro/despesas/lista_despesas.html", despesas=despesas, mes=mes, ano=ano,
        situacao=situacao, total_mes=total_mes, total_pago=total_pago, total_a_pagar=total_a_pagar,
        n_vencidas=sum(1 for d in despesas if d["vencida"]),
        contas=contas, formas=formas, hoje_iso=date.today().isoformat(),
        ano_atual=date.today().year, academia_id=academia_id)


def _volta_despesas():
    args = {k: request.form.get(k) for k in ("mes", "ano", "situacao") if request.form.get(k)}
    if request.form.get("voltar") == "fluxo":
        return redirect(url_for("financeiro_painel.fluxo", academia_id=_get_academia_id(),
                                mes=request.form.get("mes_chave") or None))
    return redirect(url_for("financeiro.lista_despesas", academia_id=_get_academia_id(), **args))


@bp_financeiro.route("/despesas/<int:despesa_id>/pagar", methods=["POST"])
@login_required
def pagar_despesa(despesa_id):
    """Registra o pagamento: de qual conta saiu, por qual forma, quando e quanto."""
    from utils import despesas_pagamento as dp
    from utils import financeiro_core as fin
    ids = _get_academias_ids()
    try:
        data_pag = date.fromisoformat((request.form.get("data_pagamento") or "")[:10])
    except ValueError:
        data_pag = None
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dp.pagar(conn, cur, despesa_id, ids, data_pagamento=data_pag,
                 id_conta=request.form.get("id_conta", type=int),
                 id_forma_pagamento=request.form.get("id_forma_pagamento", type=int),
                 valor=_parse_valor(request.form.get("valor_pago")),
                 observacoes=(request.form.get("observacoes") or "").strip() or None,
                 usuario_id=current_user.id)
        conn.commit()
        flash("Pagamento da despesa registrado.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception:
        conn.rollback()
        current_app.logger.exception("pagar despesa %s", despesa_id)
        flash("Erro ao registrar o pagamento.", "danger")
    finally:
        conn.close()
    return _volta_despesas()


@bp_financeiro.route("/despesas/<int:despesa_id>/desfazer-pagamento", methods=["POST"])
@login_required
def desfazer_pagamento_despesa(despesa_id):
    """Estorna o pagamento (fica no extrato) e a despesa volta a ficar a pagar."""
    from utils import despesas_pagamento as dp
    from utils import financeiro_core as fin
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dp.desfazer(conn, cur, despesa_id, _get_academias_ids(), usuario_id=current_user.id)
        conn.commit()
        flash("Pagamento desfeito: a despesa voltou para a pagar e o estorno ficou no extrato.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception:
        conn.rollback()
        current_app.logger.exception("desfazer pagamento despesa %s", despesa_id)
        flash("Erro ao desfazer o pagamento.", "danger")
    finally:
        conn.close()
    return _volta_despesas()


# ---------- RECEITAS: cadastrar, editar, excluir ----------
@bp_financeiro.route("/receitas/cadastrar", methods=["GET", "POST"])
@login_required
def cadastrar_receita():
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()

    if request.method == "POST":
        descricao = (request.form.get("descricao") or "").strip()
        valor = _parse_valor(request.form.get("valor"))
        data_str = request.form.get("data", "").strip()
        categoria = (request.form.get("categoria") or "").strip() or None
        observacoes = (request.form.get("observacoes") or "").strip() or None
        id_acad = request.form.get("id_academia", type=int) or academia_id
        if id_acad not in _get_academias_ids():
            id_acad = academia_id

        if not descricao:
            flash("Informe a descrição.", "danger")
            return render_template("financeiro/receitas/form_receita.html", receita=None, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())
        if valor is None or valor <= 0:
            flash("Informe um valor válido.", "danger")
            return render_template("financeiro/receitas/form_receita.html", receita=None, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())
        if not data_str:
            flash("Informe a data.", "danger")
            return render_template("financeiro/receitas/form_receita.html", receita=None, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            from utils.financeiro_core import exigir_mes_aberto
            exigir_mes_aberto(cur, id_acad, data_str)
            cur.execute(
                "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, observacoes, criado_por) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (descricao, valor, data_str, categoria, id_acad, observacoes, current_user.id),
            )
            espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
            conn.commit()
            conn.close()
            flash("Receita cadastrada com sucesso.", "success")
            return redirect(url_for("financeiro.lista_receitas", academia_id=academia_id))
        except Exception as e:
            from utils.financeiro_core import ErroFinanceiro
            flash(str(e) if isinstance(e, ErroFinanceiro) else "Erro ao salvar receita.", "danger")
            return render_template("financeiro/receitas/form_receita.html", receita=None, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())

    return render_template("financeiro/receitas/form_receita.html", receita=None, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())


@bp_financeiro.route("/receitas/editar/<int:receita_id>", methods=["GET", "POST"])
@login_required
def editar_receita(receita_id):
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()
    ids = _get_academias_ids()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    placeholders = ",".join(["%s"] * len(ids))
    try:
        cur.execute(
            "SELECT id, descricao, valor, data, categoria, id_academia, observacoes, id_mensalidade_aluno, id_cobranca_avulsa FROM receitas WHERE id = %s AND id_academia IN (" + placeholders + ")",
            (receita_id,) + tuple(ids),
        )
    except Exception:
        cur.execute(
            "SELECT id, descricao, valor, data, categoria, id_academia, observacoes FROM receitas WHERE id = %s AND id_academia IN (" + placeholders + ")",
            (receita_id,) + tuple(ids),
        )
    receita = cur.fetchone()
    conn.close()
    if not receita:
        flash("Receita não encontrada.", "warning")
        return redirect(url_for("financeiro.lista_receitas", academia_id=_get_academia_id()))
    receita.setdefault("id_mensalidade_aluno", None)
    receita.setdefault("id_cobranca_avulsa", None)
    if receita.get("id_mensalidade_aluno") or receita.get("id_cobranca_avulsa"):
        flash("Não é possível editar receitas geradas a partir de pagamento de mensalidade ou cobrança confirmada.", "danger")
        return redirect(url_for("financeiro.lista_receitas", academia_id=_get_academia_id()))

    if request.method == "POST":
        descricao = (request.form.get("descricao") or "").strip()
        valor = _parse_valor(request.form.get("valor"))
        data_str = request.form.get("data", "").strip()
        categoria = (request.form.get("categoria") or "").strip() or None
        observacoes = (request.form.get("observacoes") or "").strip() or None
        id_acad = request.form.get("id_academia", type=int) or receita.get("id_academia") or academia_id
        if id_acad not in ids:
            id_acad = receita.get("id_academia") or academia_id

        if not descricao:
            flash("Informe a descrição.", "danger")
            receita["descricao"] = request.form.get("descricao")
            receita["valor"] = request.form.get("valor")
            receita["data"] = request.form.get("data")
            receita["categoria"] = request.form.get("categoria")
            receita["observacoes"] = request.form.get("observacoes")
            return render_template("financeiro/receitas/form_receita.html", receita=receita, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())
        if valor is None or valor <= 0:
            flash("Informe um valor válido.", "danger")
            receita["descricao"] = descricao
            receita["valor"] = request.form.get("valor")
            receita["data"] = data_str
            receita["categoria"] = categoria
            receita["observacoes"] = observacoes
            return render_template("financeiro/receitas/form_receita.html", receita=receita, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())
        if not data_str:
            flash("Informe a data.", "danger")
            return render_template("financeiro/receitas/form_receita.html", receita=receita, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            # Mês fechado não muda (nem o antigo, nem o novo). O caixa acompanha
            # a edição: estorna o lançamento antigo e lança com valor/data novos.
            from utils.financeiro_core import (ErroFinanceiro, desfazer_espelho_receita,
                                               exigir_mes_aberto)
            exigir_mes_aberto(cur, receita.get("id_academia"), receita.get("data"))
            exigir_mes_aberto(cur, id_acad, data_str)
            desfazer_espelho_receita(cur, receita_id, motivo="Receita editada.",
                                     usuario_id=current_user.id)
            cur.execute(
                "UPDATE receitas SET descricao=%s, valor=%s, data=%s, categoria=%s, id_academia=%s, observacoes=%s WHERE id=%s",
                (descricao, valor, data_str, categoria, id_acad, observacoes, receita_id),
            )
            espelhar_receita(cur, receita_id, usuario_id=current_user.id)
            conn.commit()
            conn.close()
            flash("Receita atualizada.", "success")
            return redirect(url_for("financeiro.lista_receitas", academia_id=academia_id))
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            from utils.financeiro_core import ErroFinanceiro
            flash(str(e) if isinstance(e, ErroFinanceiro) else "Erro ao atualizar receita.", "danger")

    return render_template("financeiro/receitas/form_receita.html", receita=receita, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "receitas"), hoje_iso=date.today().isoformat())


@bp_financeiro.route("/receitas/excluir/<int:receita_id>", methods=["POST"])
@login_required
def excluir_receita(receita_id):
    ids = _get_academias_ids()
    try:
        ids = [int(x) for x in ids]
    except (TypeError, ValueError):
        ids = []
    if not ids:
        flash("Sem acesso a academias.", "warning")
        return redirect(url_for("painel.home"))
    academia_id = request.form.get("academia_id", type=int) or request.args.get("academia_id", type=int) or _get_academia_id()
    if academia_id not in ids:
        academia_id = ids[0]
    mes = request.form.get("mes", type=int) or request.args.get("mes", type=int) or date.today().month
    ano = request.form.get("ano", type=int) or request.args.get("ano", type=int) or date.today().year

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    # Só receita de uma academia do usuário. Havia um segundo SELECT só pelo
    # id, sem academia, que deixava apagar receita manual de qualquer academia.
    ph_ids = ",".join(["%s"] * len(ids))
    cur.execute(
        f"""SELECT id, id_mensalidade_aluno, id_cobranca_avulsa FROM receitas
            WHERE id = %s AND id_academia IN ({ph_ids})""",
        (receita_id, *ids))
    rec = cur.fetchone()
    if not rec:
        conn.close()
        flash("Receita não encontrada.", "warning")
        return redirect(url_for("financeiro.lista_receitas", academia_id=academia_id, mes=mes, ano=ano))
    if rec.get("id_mensalidade_aluno") or rec.get("id_cobranca_avulsa"):
        conn.close()
        flash("Não é possível excluir receitas geradas a partir de pagamento de mensalidade ou cobrança confirmada.", "danger")
        return redirect(url_for("financeiro.lista_receitas", academia_id=academia_id, mes=mes, ano=ano))
    try:
        cur = conn.cursor()
        from utils.financeiro_core import desfazer_espelho_receita, exigir_mes_aberto
        cur.execute("SELECT id_academia, data FROM receitas WHERE id = %s", (receita_id,))
        _rd = cur.fetchone()
        exigir_mes_aberto(cur, _rd[0], _rd[1])
        # Estorno no caixa antes de apagar: o dinheiro sai do extrato junto.
        desfazer_espelho_receita(cur, receita_id, motivo="Receita excluída.",
                                 usuario_id=getattr(current_user, "id", None))
        cur.execute(f"DELETE FROM receitas WHERE id = %s AND id_academia IN ({ph_ids})", (receita_id, *ids))
        conn.commit()
        flash("Receita excluída.", "success")
    except Exception as e:
        from utils.financeiro_core import ErroFinanceiro
        try:
            conn.rollback()
        except Exception:
            pass
        flash(str(e) if isinstance(e, ErroFinanceiro) else "Erro ao excluir receita.", "danger")
    conn.close()
    return redirect(url_for("financeiro.lista_receitas", academia_id=academia_id, mes=mes, ano=ano))


def _categorias_lancadas(academia_id, tabela):
    """Categorias já usadas pela academia, para sugerir no formulário.

    Sem sugestão, a mesma categoria acaba escrita de três formas ("Aluguel",
    "aluguel", "ALUGUEL") e os totais por categoria deixam de fazer sentido.
    """
    if tabela not in ("receitas", "despesas") or not academia_id:
        return []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            f"""SELECT DISTINCT categoria FROM {tabela}
                WHERE id_academia = %s AND categoria IS NOT NULL AND categoria <> ''
                ORDER BY categoria""",
            (academia_id,),
        )
        return [r["categoria"] for r in cur.fetchall() or []]
    except Exception:
        return []
    finally:
        cur.close()
        conn.close()


def _datas_recorrencia(inicio, frequencia, vezes):
    """Datas das `vezes` ocorrências a partir de `inicio`.

    Mensal e anual mantêm o dia de `inicio`; em meses mais curtos caem no
    último dia (31/01 -> 28/02 -> 31/03), sem "escorregar" para o dia 28.
    """
    from dateutil.relativedelta import relativedelta
    passo = {
        "semanal": lambda i: timedelta(weeks=i),
        "mensal": lambda i: relativedelta(months=i),
        "anual": lambda i: relativedelta(years=i),
    }[frequencia]
    return [inicio + passo(i) for i in range(vezes)]


@bp_financeiro.route("/despesas/cadastrar", methods=["GET", "POST"])
@login_required
def cadastrar_despesa():
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()

    def _form():
        from utils.despesas_pagamento import contas_e_formas
        _c = get_db_connection()
        try:
            contas, formas = contas_e_formas(_c.cursor(dictionary=True), academia_id)
        finally:
            _c.close()
        return render_template("financeiro/despesas/form_despesa.html", despesa=None, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "despesas"), hoje_iso=date.today().isoformat(), frequencias=RECORRENCIA_FREQUENCIAS, max_vezes=RECORRENCIA_MAX_VEZES,
                               pagamento={"contas": contas, "formas": formas})

    if request.method == "POST":
        descricao = (request.form.get("descricao") or "").strip()
        valor = _parse_valor(request.form.get("valor"))
        data_str = request.form.get("data", "").strip()
        categoria = (request.form.get("categoria") or "").strip() or None
        observacoes = (request.form.get("observacoes") or "").strip() or None
        id_acad = request.form.get("id_academia", type=int) or academia_id
        if id_acad not in _get_academias_ids():
            id_acad = academia_id
        recorrente = request.form.get("recorrente") == "1"
        frequencia = request.form.get("frequencia") or "mensal"
        vezes = request.form.get("vezes", type=int) if recorrente else 1

        if not descricao:
            flash("Informe a descrição.", "danger")
            return _form()
        if valor is None or valor <= 0:
            flash("Informe um valor válido.", "danger")
            return _form()
        if not data_str:
            flash("Informe a data.", "danger")
            return _form()
        try:
            data_inicio = date.fromisoformat(data_str)
        except ValueError:
            flash("Data inválida.", "danger")
            return _form()
        if recorrente:
            if frequencia not in RECORRENCIA_FREQUENCIAS:
                flash("Escolha a frequência da repetição.", "danger")
                return _form()
            if not vezes or not 2 <= vezes <= RECORRENCIA_MAX_VEZES:
                flash(f"Informe quantas vezes repetir (de 2 a {RECORRENCIA_MAX_VEZES}).", "danger")
                return _form()

        datas = _datas_recorrencia(data_inicio, frequencia, vezes)
        # "(3/12)" na descrição identifica a série na lista e nos relatórios.
        linhas = [
            (f"{descricao} ({i}/{vezes})" if vezes > 1 else descricao, valor, d.isoformat(), categoria, id_acad, observacoes, current_user.id)
            for i, d in enumerate(datas, start=1)
        ]

        from utils import despesas_pagamento as dp
        from utils import financeiro_core as fin
        ja_paga = request.form.get("ja_paga") == "1"
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            ids_novas = []
            for linha in linhas:
                cur.execute(
                    "INSERT INTO despesas (descricao, valor, data, categoria, id_academia, observacoes, criado_por) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    linha,
                )
                ids_novas.append(cur.lastrowid)
            if ja_paga:
                # Na recorrente, só a primeira ocorrência já está paga.
                try:
                    data_pag = date.fromisoformat((request.form.get("data_pagamento") or "")[:10])
                except ValueError:
                    data_pag = None
                dp.pagar(conn, cur, ids_novas[0], [id_acad], data_pagamento=data_pag,
                         id_conta=request.form.get("id_conta", type=int),
                         id_forma_pagamento=request.form.get("id_forma_pagamento", type=int),
                         valor=valor, usuario_id=current_user.id)
            conn.commit()
            if vezes > 1:
                flash(f"Despesa recorrente cadastrada: {vezes} lançamentos, de {datas[0].strftime('%d/%m/%Y')} a {datas[-1].strftime('%d/%m/%Y')}."
                      + (" A primeira já entrou como paga." if ja_paga else ""), "success")
            else:
                flash("Despesa cadastrada e paga." if ja_paga else "Despesa cadastrada com sucesso.", "success")
            return redirect(url_for("financeiro.lista_despesas", academia_id=academia_id,
                                    mes=datas[0].month, ano=datas[0].year))
        except fin.ErroFinanceiro as e:
            conn.rollback()
            flash(f"Nada foi salvo: {e}", "danger")
            return _form()
        except Exception:
            conn.rollback()
            current_app.logger.exception("cadastrar despesa")
            flash("Erro ao salvar despesa.", "danger")
            return _form()
        finally:
            conn.close()

    return _form()


@bp_financeiro.route("/despesas/editar/<int:despesa_id>", methods=["GET", "POST"])
@login_required
def editar_despesa(despesa_id):
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()
    ids = _get_academias_ids()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    placeholders = ",".join(["%s"] * len(ids))
    cur.execute(
        "SELECT id, descricao, valor, data, categoria, id_academia, observacoes FROM despesas WHERE id = %s AND id_academia IN (" + placeholders + ")",
        (despesa_id,) + tuple(ids),
    )
    despesa = cur.fetchone()
    conn.close()

    if not despesa:
        flash("Despesa não encontrada.", "warning")
        return redirect(url_for("financeiro.lista_despesas", academia_id=_get_academia_id()))

    if request.method == "POST":
        descricao = (request.form.get("descricao") or "").strip()
        valor = _parse_valor(request.form.get("valor"))
        data_str = request.form.get("data", "").strip()
        categoria = (request.form.get("categoria") or "").strip() or None
        observacoes = (request.form.get("observacoes") or "").strip() or None
        id_acad = request.form.get("id_academia", type=int) or despesa.get("id_academia") or academia_id
        if id_acad not in ids:
            id_acad = despesa.get("id_academia") or academia_id

        if not descricao:
            flash("Informe a descrição.", "danger")
            despesa["descricao"] = request.form.get("descricao")
            despesa["valor"] = request.form.get("valor")
            despesa["data"] = request.form.get("data")
            despesa["categoria"] = request.form.get("categoria")
            despesa["observacoes"] = request.form.get("observacoes")
            return render_template("financeiro/despesas/form_despesa.html", despesa=despesa, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "despesas"), hoje_iso=date.today().isoformat())
        if valor is None or valor <= 0:
            flash("Informe um valor válido.", "danger")
            despesa["descricao"] = descricao
            despesa["valor"] = request.form.get("valor")
            despesa["data"] = data_str
            despesa["categoria"] = categoria
            despesa["observacoes"] = observacoes
            return render_template("financeiro/despesas/form_despesa.html", despesa=despesa, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "despesas"), hoje_iso=date.today().isoformat())
        if not data_str:
            flash("Informe a data.", "danger")
            return render_template("financeiro/despesas/form_despesa.html", despesa=despesa, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "despesas"), hoje_iso=date.today().isoformat())

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                "UPDATE despesas SET descricao=%s, valor=%s, data=%s, categoria=%s, id_academia=%s, observacoes=%s WHERE id=%s",
                (descricao, valor, data_str, categoria, id_acad, observacoes, despesa_id),
            )
            conn.commit()
            conn.close()
            flash("Despesa atualizada.", "success")
            return redirect(url_for("financeiro.lista_despesas", academia_id=academia_id))
        except Exception:
            flash("Erro ao atualizar despesa.", "danger")

    return render_template("financeiro/despesas/form_despesa.html", despesa=despesa, academias=academias, academia_id=academia_id, categorias_sugeridas=_categorias_lancadas(academia_id, "despesas"), hoje_iso=date.today().isoformat())


@bp_financeiro.route("/despesas/excluir/<int:despesa_id>", methods=["POST"])
@login_required
def excluir_despesa(despesa_id):
    ids = _get_academias_ids()
    if not ids:
        return redirect(url_for("painel.home"))
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        ph = ",".join(["%s"] * len(ids))
        # Paga, a despesa tem uma saída no caixa: apagá-la deixaria o dinheiro
        # saindo sem motivo. Desfazer o pagamento primeiro registra o estorno.
        from utils.despesas_pagamento import esta_paga
        if esta_paga(cur, despesa_id):
            conn.close()
            flash("Esta despesa já foi paga. Desfaça o pagamento antes de excluir.", "warning")
            return _volta_despesas()
        cur.execute("DELETE FROM despesas WHERE id = %s AND id_academia IN (" + ph + ")", (despesa_id,) + tuple(ids))
        conn.commit()
        conn.close()
        flash("Despesa excluída.", "success")
    except Exception:
        flash("Erro ao excluir despesa.", "danger")
    return redirect(url_for("financeiro.lista_despesas", academia_id=_get_academia_id()))


# ---------------------------------------------------------------------
# Recibo de pagamento (PDF) — utils/recibo.py
# ---------------------------------------------------------------------
def _usuario_e_do_aluno(cur, usuario_id, aluno_id):
    """O próprio aluno, ou responsável (vínculo ou CPF do responsável financeiro)."""
    cur.execute("SELECT cpf FROM usuarios WHERE id = %s", (usuario_id,))
    cpf = "".join(ch for ch in str((cur.fetchone() or {}).get("cpf") or "") if ch.isdigit())
    cur.execute(
        """SELECT 1 FROM alunos a WHERE a.id = %s AND (
               a.usuario_id = %s
            OR EXISTS (SELECT 1 FROM responsavel_alunos ra WHERE ra.aluno_id = a.id AND ra.usuario_id = %s)
            OR (%s <> '' AND REPLACE(REPLACE(REPLACE(COALESCE(a.responsavel_financeiro_cpf, ''),
                                     '.', ''), '-', ''), ' ', '') = %s))""",
        (aluno_id, usuario_id, usuario_id, cpf, cpf))
    return cur.fetchone() is not None


@bp_financeiro.route("/recibo/<tipo>/<int:registro_id>.pdf")
@login_required
def recibo_pdf(tipo, registro_id):
    """Recibo da mensalidade/avulsa paga. Abre para a equipe da academia da
    cobrança e para o próprio aluno ou responsável."""
    from flask import Response
    from utils import recibo
    from utils.contexto_logo import buscar_logo_arquivo
    if tipo not in ("mensalidade", "avulsa"):
        abort(404)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        d = recibo.dados(cur, tipo, registro_id)
        if not d:
            abort(404)
        equipe = (current_user.has_role("admin") or current_user.has_role("gestor_academia")
                  or current_user.has_role("professor") or current_user.has_role("gestor_associacao"))
        permitido = (equipe and d["academia"].get("id") in (_get_academias_ids() or [])) \
            or _usuario_e_do_aluno(cur, current_user.id, d["aluno_id"])
        if not permitido:
            abort(404)
    finally:
        conn.close()
    conteudo = recibo.pdf(d, buscar_logo_arquivo("academia", d["academia"].get("id")))
    nome = f"recibo-{d['numero']}.pdf"
    disp = "attachment" if request.args.get("baixar") else "inline"
    return Response(conteudo, mimetype="application/pdf",
                    headers={"Content-Disposition": f'{disp}; filename="{nome}"'})
