"""Painel do financeiro: cadastros de planos, descontos e formas de pagamento.
Mesmo blueprint (financeiro_painel)."""
from decimal import Decimal
from flask import render_template, request, flash, current_app
from flask_login import login_required
from config import get_db_connection
from blueprints.financeiro.routes import _get_academia_id

from .painel import (  # noqa: F401  (compartilhado com painel.py)
    FORMAS_PADRAO, _ctx_base, _dec, _sem_academia, _volta, bp_financeiro_painel,
)


# =====================================================================
# Planos de mensalidade  (tabela `mensalidades`)
# =====================================================================
@bp_financeiro_painel.route("/planos")
@login_required
def planos():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    editar = request.args.get("editar", type=int)
    novo = request.args.get("novo") == "1"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, nome, descricao, valor, COALESCE(ativo, 0) AS ativo, criado_em,
                      COALESCE(aplicar_juros_multas, 0) AS aplicar_juros_multas,
                      COALESCE(percentual_multa_mes, 2) AS percentual_multa_mes,
                      COALESCE(percentual_juros_dia, 0.0333) AS percentual_juros_dia,
                      COALESCE(periodicidade, 'mensal') AS periodicidade
               FROM mensalidades WHERE id_academia = %s ORDER BY ativo DESC, nome""",
            (academia_id,),
        )
        lista = cur.fetchall()
        # Modalidades de cada plano e a divisão do valor (PM-01).
        from utils import planos_modalidade as pmod
        pmod.anotar(cur, lista)
        cur.execute("""SELECT m.id, m.nome, m.cor FROM modalidade m
                       JOIN academia_modalidades am ON am.modalidade_id = m.id
                       WHERE am.academia_id = %s AND m.ativo = 1 ORDER BY m.nome""", (academia_id,))
        modalidades_academia = cur.fetchall()
    finally:
        conn.close()

    pendencias = {
        "sem_modalidade": [p for p in lista if p["ativo"] and not p["modalidades_plano"]],
        "sem_divisao": [p for p in lista if p["ativo"] and p["modalidades_plano"] and not p["rateio_ok"]],
    }
    # Filtro: o da tela, ou a modalidade em foco no topo do sistema.
    from utils.multimodalidade import contexto_id
    filtro_mod = request.args.get("modalidade", type=int)
    if filtro_mod is None and "modalidade" not in request.args:
        filtro_mod = contexto_id(academia_id)
    lista_completa = lista
    if filtro_mod:
        lista = [p for p in lista if not p["modalidades_plano"] or any(m["id"] == filtro_mod for m in p["modalidades_plano"])]

    em_edicao = next((p for p in lista_completa if p["id"] == editar), None) if editar else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="planos", lista=lista, modalidades_academia=modalidades_academia,
        pendencias=pendencias, filtro_mod=filtro_mod,
        n_ativos=sum(1 for p in lista if p["ativo"]),
        n_inativos=sum(1 for p in lista if not p["ativo"]),
        mostrar_form=bool(novo or em_edicao), em_edicao=em_edicao,
    )
    return render_template("financeiro/painel/planos.html", **ctx)


@bp_financeiro_painel.route("/planos/salvar", methods=["POST"])
@login_required
def planos_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    plano_id = request.form.get("id", type=int)
    nome = (request.form.get("nome") or "").strip()
    descricao = (request.form.get("descricao") or "").strip()
    valor = _dec(request.form.get("valor"))
    # O select manda "1"/"0"; "ativo" fica como padrão de quem vier sem o campo.
    ativo = 0 if str(request.form.get("ativo") or "ativo") in ("0", "inativo") else 1
    aplicar_juros = 1 if str(request.form.get("aplicar_juros_multas") or "0") == "1" else 0
    pct_multa = _dec(request.form.get("percentual_multa_mes"), "2") if aplicar_juros else Decimal("2")
    pct_juros_dia = _dec(request.form.get("percentual_juros_dia"), "0.0333") if aplicar_juros else Decimal("0.0333")
    periodicidade = "diaria" if request.form.get("periodicidade") == "diaria" else "mensal"

    if not nome or valor <= 0:
        flash("Informe o nome do plano e um valor maior que zero.", "danger")
        return _volta("financeiro_painel.planos", academia_id, novo=1)

    # Modalidades do plano e a parte de cada uma no valor (obrigatória no combo).
    from utils import planos_modalidade as pmod
    _c = get_db_connection(); _k = _c.cursor(dictionary=True)
    try:
        _k.execute("""SELECT m.id, m.nome FROM modalidade m JOIN academia_modalidades am ON am.modalidade_id = m.id
                      WHERE am.academia_id = %s AND m.ativo = 1""", (academia_id,))
        mods_academia = _k.fetchall()
    finally:
        _k.close(); _c.close()
    linhas_mod, erros_mod = pmod.ler_form(request.form, mods_academia, valor)
    if erros_mod:
        for e in erros_mod:
            flash(e, "danger")
        return (_volta("financeiro_painel.planos", academia_id, editar=plano_id) if plano_id
                else _volta("financeiro_painel.planos", academia_id, novo=1))

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if plano_id:
            cur.execute(
                """UPDATE mensalidades SET nome=%s, descricao=%s, valor=%s, ativo=%s,
                          aplicar_juros_multas=%s, percentual_multa_mes=%s, percentual_juros_dia=%s,
                          periodicidade=%s
                   WHERE id=%s AND id_academia=%s""",
                (nome, descricao, valor, ativo, aplicar_juros, pct_multa, pct_juros_dia,
                 periodicidade, plano_id, academia_id),
            )
            cur.execute("SELECT 1 FROM mensalidades WHERE id = %s AND id_academia = %s",
                        (plano_id, academia_id))
            if cur.fetchone():
                pmod.gravar(cur, plano_id, linhas_mod)
            flash("Plano atualizado.", "success")
        else:
            cur.execute(
                """INSERT INTO mensalidades (nome, descricao, valor, id_academia, ativo,
                                            aplicar_juros_multas, percentual_multa_mes, percentual_juros_dia,
                                            periodicidade)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (nome, descricao, valor, academia_id, ativo,
                 aplicar_juros, pct_multa, pct_juros_dia, periodicidade),
            )
            pmod.gravar(cur, cur.lastrowid, linhas_mod)
            flash("Plano cadastrado.", "success")
        conn.commit()
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — salvar plano: {e}", exc_info=True)
        flash(f"Não foi possível salvar o plano: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.planos", academia_id)


@bp_financeiro_painel.route("/planos/<int:plano_id>/alternar", methods=["POST"])
@login_required
def planos_alternar(plano_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE mensalidades SET ativo = IF(COALESCE(ativo,0)=1, 0, 1)
               WHERE id=%s AND id_academia=%s""",
            (plano_id, academia_id),
        )
        conn.commit()
        flash("Situação do plano alterada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao alterar o plano: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.planos", academia_id)


@bp_financeiro_painel.route("/planos/<int:plano_id>/excluir", methods=["POST"])
@login_required
def planos_excluir(plano_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT COUNT(*) AS n FROM mensalidade_aluno WHERE mensalidade_id=%s", (plano_id,))
        if (cur.fetchone() or {}).get("n"):
            # Plano com histórico não é apagado — vira inativo, preservando as cobranças.
            cur.execute("UPDATE mensalidades SET ativo=0 WHERE id=%s AND id_academia=%s",
                        (plano_id, academia_id))
            conn.commit()
            flash("O plano tem mensalidades lançadas, então foi desativado em vez de excluído.", "warning")
        else:
            cur.execute("DELETE FROM mensalidades WHERE id=%s AND id_academia=%s",
                        (plano_id, academia_id))
            conn.commit()
            flash("Plano excluído.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao excluir o plano: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.planos", academia_id)


# =====================================================================
# Descontos
# =====================================================================
@bp_financeiro_painel.route("/descontos")
@login_required
def descontos():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    editar = request.args.get("editar", type=int)
    novo = request.args.get("novo") == "1"
    filtro = (request.args.get("filtro") or "todos").lower()
    if filtro not in ("todos", "ativo", "inativo"):
        filtro = "todos"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, nome, descricao, tipo, valor, COALESCE(ativo,0) AS ativo, criado_em,
                      COALESCE(aplicar_apenas_pagamento_em_dia, 1) AS aplicar_apenas_pagamento_em_dia
               FROM descontos WHERE id_academia = %s ORDER BY ativo DESC, nome""",
            (academia_id,),
        )
        todos = cur.fetchall()
    finally:
        conn.close()

    if filtro == "ativo":
        lista = [d for d in todos if d["ativo"]]
    elif filtro == "inativo":
        lista = [d for d in todos if not d["ativo"]]
    else:
        lista = todos

    em_edicao = next((d for d in todos if d["id"] == editar), None) if editar else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="descontos", lista=lista, filtro=filtro,
        n_ativos=sum(1 for d in todos if d["ativo"]),
        n_inativos=sum(1 for d in todos if not d["ativo"]),
        mostrar_form=bool(novo or em_edicao), em_edicao=em_edicao,
    )
    return render_template("financeiro/painel/descontos.html", **ctx)


@bp_financeiro_painel.route("/descontos/salvar", methods=["POST"])
@login_required
def descontos_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    desconto_id = request.form.get("id", type=int)
    nome = (request.form.get("nome") or "").strip()
    tipo = (request.form.get("tipo") or "percentual").lower()
    if tipo not in ("percentual", "valor_fixo"):
        tipo = "percentual"
    valor = _dec(request.form.get("valor"))
    descricao = (request.form.get("descricao") or "").strip()
    ativo = 1 if (request.form.get("ativo") or "ativo") == "ativo" else 0
    # Checkbox: ausente no POST significa desmarcado, e aí o desconto vale
    # também em atraso. O cálculo já respeitava a coluna; faltava a tela.
    apenas_em_dia = 1 if request.form.get("aplicar_apenas_pagamento_em_dia") == "1" else 0

    if not nome or valor <= 0:
        flash("Informe o nome do desconto e um valor maior que zero.", "danger")
        return _volta("financeiro_painel.descontos", academia_id, novo=1)
    if tipo == "percentual" and valor > 100:
        flash("Um desconto percentual não pode passar de 100%.", "danger")
        return _volta("financeiro_painel.descontos", academia_id, novo=1)

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if desconto_id:
            cur.execute(
                """UPDATE descontos SET nome=%s, tipo=%s, valor=%s, descricao=%s, ativo=%s,
                          aplicar_apenas_pagamento_em_dia=%s
                   WHERE id=%s AND id_academia=%s""",
                (nome, tipo, valor, descricao, ativo, apenas_em_dia, desconto_id, academia_id),
            )
            flash("Desconto atualizado.", "success")
        else:
            cur.execute(
                """INSERT INTO descontos (nome, descricao, tipo, valor, id_academia, ativo,
                                         aplicar_apenas_pagamento_em_dia)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (nome, descricao, tipo, valor, academia_id, ativo, apenas_em_dia),
            )
            flash("Desconto cadastrado.", "success")
        conn.commit()
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — salvar desconto: {e}", exc_info=True)
        flash(f"Não foi possível salvar o desconto: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.descontos", academia_id)


@bp_financeiro_painel.route("/descontos/<int:desconto_id>/alternar", methods=["POST"])
@login_required
def descontos_alternar(desconto_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE descontos SET ativo = IF(COALESCE(ativo,0)=1, 0, 1)
               WHERE id=%s AND id_academia=%s""",
            (desconto_id, academia_id),
        )
        conn.commit()
        flash("Situação do desconto alterada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao alterar o desconto: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.descontos", academia_id)


@bp_financeiro_painel.route("/descontos/<int:desconto_id>/excluir", methods=["POST"])
@login_required
def descontos_excluir(desconto_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT COUNT(*) AS n FROM mensalidade_aluno WHERE id_desconto=%s", (desconto_id,))
        if (cur.fetchone() or {}).get("n"):
            cur.execute("UPDATE descontos SET ativo=0 WHERE id=%s AND id_academia=%s",
                        (desconto_id, academia_id))
            conn.commit()
            flash("O desconto já foi usado em cobranças, então foi desativado em vez de excluído.", "warning")
        else:
            cur.execute("DELETE FROM descontos WHERE id=%s AND id_academia=%s",
                        (desconto_id, academia_id))
            conn.commit()
            flash("Desconto excluído.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao excluir o desconto: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.descontos", academia_id)


@bp_financeiro_painel.route("/formas")
@login_required
def formas():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    editar = request.args.get("editar", type=int)
    novo = request.args.get("novo") == "1"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, nome, ordem, COALESCE(ativo,1) AS ativo, criado_em
               FROM formas_pagamento WHERE id_academia=%s ORDER BY ordem, nome""",
            (academia_id,),
        )
        lista = cur.fetchall()

        # Quantas cobranças já usam cada forma — define se dá para excluir.
        cur.execute(
            """SELECT id_forma_pagamento AS fid, COUNT(*) AS n
               FROM mensalidade_aluno WHERE id_forma_pagamento IS NOT NULL
               GROUP BY id_forma_pagamento""",
        )
        usos = {r["fid"]: r["n"] for r in cur.fetchall()}
    finally:
        conn.close()

    for f in lista:
        f["usos"] = usos.get(f["id"], 0)

    em_edicao = next((f for f in lista if f["id"] == editar), None) if editar else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="formas", lista=lista,
        n_ativos=sum(1 for f in lista if f["ativo"]),
        n_inativos=sum(1 for f in lista if not f["ativo"]),
        mostrar_form=bool(novo or em_edicao), em_edicao=em_edicao,
        padroes=FORMAS_PADRAO,
    )
    return render_template("financeiro/painel/formas.html", **ctx)


@bp_financeiro_painel.route("/formas/salvar", methods=["POST"])
@login_required
def formas_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    forma_id = request.form.get("id", type=int)
    nome = (request.form.get("nome") or "").strip()
    ordem = request.form.get("ordem", type=int) or 0
    ativo = 1 if (request.form.get("ativo") or "ativo") == "ativo" else 0

    if not nome:
        flash("Informe o nome da forma de pagamento.", "danger")
        return _volta("financeiro_painel.formas", academia_id, novo=1)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Nome repetido na mesma academia confunde na hora de dar baixa.
        cur.execute(
            """SELECT id FROM formas_pagamento
               WHERE id_academia=%s AND LOWER(nome)=LOWER(%s) AND id <> %s""",
            (academia_id, nome, forma_id or 0),
        )
        if cur.fetchone():
            flash(f'Já existe uma forma chamada "{nome}" nesta academia.', "warning")
            return _volta("financeiro_painel.formas", academia_id)

        if forma_id:
            cur.execute(
                """UPDATE formas_pagamento SET nome=%s, ordem=%s, ativo=%s
                   WHERE id=%s AND id_academia=%s""",
                (nome[:80], ordem, ativo, forma_id, academia_id),
            )
            flash("Forma de pagamento atualizada.", "success")
        else:
            if not ordem:
                cur.execute(
                    "SELECT COALESCE(MAX(ordem),0)+1 AS o FROM formas_pagamento WHERE id_academia=%s",
                    (academia_id,),
                )
                ordem = int((cur.fetchone() or {}).get("o") or 1)
            cur.execute(
                """INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo)
                   VALUES (%s, %s, %s, %s)""",
                (academia_id, nome[:80], ordem, ativo),
            )
            flash("Forma de pagamento cadastrada.", "success")
        conn.commit()
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — salvar forma: {e}", exc_info=True)
        flash(f"Não foi possível salvar: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)


@bp_financeiro_painel.route("/formas/padrao", methods=["POST"])
@login_required
def formas_padrao():
    """Cria de uma vez as formas mais comuns — atalho para academia recém-criada."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    criadas = 0
    try:
        cur.execute("SELECT LOWER(nome) AS n FROM formas_pagamento WHERE id_academia=%s",
                    (academia_id,))
        existentes = {r["n"] for r in cur.fetchall()}
        cur.execute("SELECT COALESCE(MAX(ordem),0) AS o FROM formas_pagamento WHERE id_academia=%s",
                    (academia_id,))
        ordem = int((cur.fetchone() or {}).get("o") or 0)

        for nome in FORMAS_PADRAO:
            if nome.lower() in existentes:
                continue
            ordem += 1
            cur.execute(
                """INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo)
                   VALUES (%s, %s, %s, 1)""",
                (academia_id, nome, ordem),
            )
            criadas += 1
        conn.commit()
        flash(f"{criadas} forma(s) de pagamento criada(s)." if criadas
              else "As formas padrão já estavam cadastradas.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao criar as formas padrão: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)


@bp_financeiro_painel.route("/formas/<int:forma_id>/alternar", methods=["POST"])
@login_required
def formas_alternar(forma_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE formas_pagamento SET ativo = IF(COALESCE(ativo,1)=1, 0, 1)
               WHERE id=%s AND id_academia=%s""",
            (forma_id, academia_id),
        )
        conn.commit()
        flash("Situação da forma de pagamento alterada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao alterar: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)


@bp_financeiro_painel.route("/formas/<int:forma_id>/excluir", methods=["POST"])
@login_required
def formas_excluir(forma_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Forma já usada em baixas vira inativa: excluir apagaria o histórico.
        cur.execute("SELECT COUNT(*) AS n FROM mensalidade_aluno WHERE id_forma_pagamento=%s",
                    (forma_id,))
        usada = int((cur.fetchone() or {}).get("n") or 0)
        if not usada:
            cur.execute("SELECT COUNT(*) AS n FROM receitas WHERE id_forma_pagamento=%s",
                        (forma_id,))
            usada = int((cur.fetchone() or {}).get("n") or 0)

        if usada:
            cur.execute("UPDATE formas_pagamento SET ativo=0 WHERE id=%s AND id_academia=%s",
                        (forma_id, academia_id))
            conn.commit()
            flash(f"Esta forma já foi usada em {usada} lançamento(s), então foi "
                  "desativada em vez de excluída.", "warning")
        else:
            cur.execute("DELETE FROM formas_pagamento WHERE id=%s AND id_academia=%s",
                        (forma_id, academia_id))
            conn.commit()
            flash("Forma de pagamento excluída.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao excluir: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)
