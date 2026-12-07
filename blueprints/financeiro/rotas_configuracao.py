"""Configuração do financeiro: formas de pagamento, planos (cadastro/edição) e
geração mensal (manual e rotina diária). Mesmo blueprint do financeiro."""
from flask import render_template, request, redirect, url_for, flash, session, jsonify, current_app
from flask_login import login_required, current_user
from datetime import date
from decimal import Decimal
from config import get_db_connection
from utils.planos_modalidade import filtrar_contexto as filtrar_planos
from utils.alunos_academias import filtro_alunos_da_academia

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _baixar_mensalidade_recorrente, _ensure_formas_padrao, _fp_catalog_table_exists,
    _gateway_config_academia, _gateway_tem_recorrencia, _get_academia_id,
    _get_academias_for_select, _get_academias_ids, _parse_valor, _sumup_client,
    _tem_coluna, _valor_com_desconto, bp_financeiro,
)


def _normaliza_forma_academia_catalogo_row(row):
    """ativo/fp_id consistentes para o template (MySQL pode devolver tipos que no Jinja viram truthy errado)."""
    if not row:
        return row
    v = row.get("ativo")
    try:
        row["ativo"] = 1 if int(v) != 0 else 0
    except (TypeError, ValueError):
        row["ativo"] = 1 if v in (True, "1", "t", "true", "yes") else 0
    fid = row.get("fp_id")
    if fid is not None:
        try:
            row["fp_id"] = int(fid)
        except (TypeError, ValueError):
            row["fp_id"] = None
    return row


def _sync_catalog_item_to_academias(cursor, id_associacao, catalog_id, nome, ordem):
    """Cria/atualiza linhas em formas_pagamento para todas as academias da associação."""
    cursor.execute("SELECT id FROM academias WHERE id_associacao = %s", (id_associacao,))
    for r in cursor.fetchall():
        aid = r["id"]
        cursor.execute(
            """
            INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo, id_catalogo)
            VALUES (%s, %s, %s, 1, %s)
            ON DUPLICATE KEY UPDATE nome = VALUES(nome), ordem = VALUES(ordem)
            """,
            (aid, nome[:80], int(ordem), catalog_id),
        )


@bp_financeiro.route("/formas-pagamento", methods=["GET", "POST"])
@login_required
def formas_pagamento():
    """Catálogo na associação (se migrations aplicadas); academia só ativa/desativa. Sem catálogo: comportamento anterior."""
    modo_fp = session.get("modo_painel")
    pode_assoc = modo_fp == "associacao" and (
        current_user.has_role("gestor_associacao") or current_user.has_role("admin")
    )
    pode_acad = modo_fp == "academia" and (
        current_user.has_role("gestor_academia") or current_user.has_role("admin")
    )
    if not (pode_assoc or pode_acad):
        flash("Acesso permitido ao gestor da associação (modo Associação) ou ao gestor da academia (modo Academia).", "danger")
        if modo_fp == "academia":
            aid = _get_academia_id()
            if aid:
                return redirect(url_for("academia.configuracoes_academia", academia_id=aid))
            return redirect(url_for("painel.home"))
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    use_catalog = _fp_catalog_table_exists(cur)

    # ── Modo Associação + catálogo: só itens globais da associação ─────────────
    if use_catalog and pode_assoc:
        id_assoc = getattr(current_user, "id_associacao", None)
        if current_user.has_role("admin") and not id_assoc:
            id_assoc = request.args.get("associacao_id", type=int)
        if not id_assoc:
            conn.close()
            flash("Associação não identificada.", "warning")
            return redirect(url_for("associacao.gerenciamento_associacao"))

        if request.method == "POST":
            acao = (request.form.get("acao") or "").strip()
            try:
                if acao == "adicionar_catalogo":
                    nome = (request.form.get("nome") or "").strip()
                    if nome:
                        cur.execute(
                            """
                            SELECT COALESCE(MAX(ordem), 0) + 1 AS o
                            FROM formas_pagamento_catalogo WHERE id_associacao = %s
                            """,
                            (id_assoc,),
                        )
                        row_o = cur.fetchone() or {}
                        ordem = int(row_o.get("o") or 1)
                        cur.execute(
                            """
                            INSERT INTO formas_pagamento_catalogo (id_associacao, nome, ordem)
                            VALUES (%s, %s, %s)
                            """,
                            (id_assoc, nome[:80], ordem),
                        )
                        cid = cur.lastrowid
                        _sync_catalog_item_to_academias(cur, id_assoc, cid, nome[:80], ordem)
                        conn.commit()
                        flash(
                            "Forma incluída no catálogo e criada em todas as academias (ativas). "
                            "Cada academia pode desativar as que não usar.",
                            "success",
                        )
                    else:
                        flash("Informe o nome da forma de pagamento.", "warning")
                elif acao == "excluir_catalogo" and request.form.get("catalogo_id", type=int):
                    cid = request.form.get("catalogo_id", type=int)
                    cur.execute(
                        """
                        DELETE FROM formas_pagamento_catalogo
                        WHERE id = %s AND id_associacao = %s
                        """,
                        (cid, id_assoc),
                    )
                    conn.commit()
                    flash("Forma removida do catálogo.", "success")
            except Exception as e:
                try:
                    conn.rollback()
                except Exception:
                    pass
                flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
            conn.close()
            redir_kw = {}
            if current_user.has_role("admin"):
                redir_kw["associacao_id"] = id_assoc
            return redirect(url_for("financeiro.formas_pagamento", **redir_kw))

        cur.execute(
            """
            SELECT id, nome, ordem FROM formas_pagamento_catalogo
            WHERE id_associacao = %s ORDER BY ordem, nome
            """,
            (id_assoc,),
        )
        cat_rows = cur.fetchall()
        conn.close()
        back_url = url_for("associacao.gerenciamento_associacao")
        return render_template(
            "financeiro/formas_pagamento.html",
            academias=[],
            academia_id=None,
            formas=[],
            formas_catalogo=cat_rows,
            use_catalog=True,
            modo_catalogo_associacao=True,
            id_associacao=id_assoc,
            back_url=back_url,
            formas_modo_contexto=modo_fp,
        )

    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        conn.close()
        return redirect(url_for("painel.home"))

    ac_param = request.args.get("academia_id", type=int) or request.form.get("academia_id", type=int)
    ids = _get_academias_ids()
    if ac_param and ids and ac_param in ids:
        session["finance_academia_id"] = ac_param
        session["academia_gerenciamento_id"] = ac_param
        academia_id = ac_param

    cur = conn.cursor(dictionary=True)

    # ── Modo Academia + catálogo: lista do catálogo da associação + toggle ativo ──
    if use_catalog and pode_acad:
        if request.method == "POST":
            acao = (request.form.get("acao") or "").strip()
            try:
                if acao == "toggle_academia_cat":
                    fp_id = request.form.get("fp_id", type=int)
                    cid = request.form.get("catalogo_id", type=int)
                    if fp_id:
                        cur.execute(
                            """
                            UPDATE formas_pagamento
                            SET ativo = IF(ativo = 1, 0, 1)
                            WHERE id = %s AND id_academia = %s
                            """,
                            (fp_id, academia_id),
                        )
                    elif cid:
                        cur.execute(
                            """
                            SELECT c.nome, c.ordem
                            FROM formas_pagamento_catalogo c
                            INNER JOIN academias ac ON ac.id = %s AND ac.id_associacao = c.id_associacao
                            WHERE c.id = %s
                            """,
                            (academia_id, cid),
                        )
                        cr = cur.fetchone()
                        if cr:
                            cur.execute(
                                """
                                INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo, id_catalogo)
                                VALUES (%s, %s, %s, 1, %s)
                                ON DUPLICATE KEY UPDATE ativo = 1
                                """,
                                (
                                    academia_id,
                                    cr["nome"],
                                    int(cr["ordem"] or 0),
                                    cid,
                                ),
                            )
                    conn.commit()
                    flash("Situação atualizada.", "success")
            except Exception as e:
                try:
                    conn.rollback()
                except Exception:
                    pass
                flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
            conn.close()
            return redirect(url_for("financeiro.formas_pagamento", academia_id=academia_id))

        rows = []
        try:
            _ensure_formas_padrao(cur, academia_id)
            cur.execute(
                """
                SELECT c.id AS catalogo_id, c.nome, c.ordem,
                       fp.id AS fp_id, COALESCE(fp.ativo, 0) AS ativo
                FROM formas_pagamento_catalogo c
                INNER JOIN academias ac ON ac.id = %s AND ac.id_associacao = c.id_associacao
                LEFT JOIN formas_pagamento fp
                  ON fp.id_catalogo = c.id AND fp.id_academia = ac.id
                ORDER BY c.ordem, c.nome
                """,
                (academia_id,),
            )
            rows = cur.fetchall()
            for _r in rows:
                _normaliza_forma_academia_catalogo_row(_r)
        except Exception as e:
            flash(f"Tabela/catálogo indisponível: {e}", "warning")
        conn.close()
        back_url = url_for("academia.configuracoes_academia", academia_id=academia_id)
        academias = _get_academias_for_select()
        return render_template(
            "financeiro/formas_pagamento.html",
            academias=academias,
            academia_id=academia_id,
            formas=rows,
            formas_catalogo=[],
            use_catalog=True,
            modo_catalogo_associacao=False,
            id_associacao=None,
            back_url=back_url,
            formas_modo_contexto=modo_fp,
        )

    # ── Legado (sem tabela de catálogo): igual ao comportamento anterior ────────
    if request.method == "POST":
        acao = (request.form.get("acao") or "").strip()
        try:
            if acao == "adicionar":
                nome = (request.form.get("nome") or "").strip()
                if nome:
                    _ensure_formas_padrao(cur, academia_id)
                    cur.execute(
                        "SELECT COALESCE(MAX(ordem), 0) + 1 AS o FROM formas_pagamento WHERE id_academia = %s",
                        (academia_id,),
                    )
                    row_o = cur.fetchone() or {}
                    ordem = int(row_o.get("o") or 1)
                    cur.execute(
                        """
                        INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo)
                        VALUES (%s, %s, %s, 1)
                        """,
                        (academia_id, nome[:80], ordem),
                    )
                    conn.commit()
                    flash("Forma de pagamento adicionada.", "success")
                else:
                    flash("Informe o nome da forma de pagamento.", "warning")
            elif acao == "toggle" and request.form.get("id", type=int):
                fid = request.form.get("id", type=int)
                cur.execute(
                    """
                    UPDATE formas_pagamento
                    SET ativo = IF(ativo = 1, 0, 1)
                    WHERE id = %s AND id_academia = %s
                    """,
                    (fid, academia_id),
                )
                conn.commit()
                flash("Situação atualizada.", "success")
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
        conn.close()
        return redirect(url_for("financeiro.formas_pagamento", academia_id=academia_id))

    academias = _get_academias_for_select()
    rows = []
    try:
        _ensure_formas_padrao(cur, academia_id)
        cur.execute(
            """
            SELECT id, nome, ordem, ativo
            FROM formas_pagamento
            WHERE id_academia = %s
            ORDER BY ordem, nome
            """,
            (academia_id,),
        )
        rows = cur.fetchall()
    except Exception as e:
        flash(
            "Tabela indisponível. Execute o script migrations/add_formas_pagamento.sql no banco. "
            f"Detalhe: {e}",
            "warning",
        )
    conn.close()

    if modo_fp == "academia":
        back_url = url_for("academia.configuracoes_academia", academia_id=academia_id)
    else:
        back_url = url_for("associacao.gerenciamento_associacao")

    return render_template(
        "financeiro/formas_pagamento.html",
        academias=academias,
        academia_id=academia_id,
        formas=rows,
        formas_catalogo=[],
        use_catalog=False,
        modo_catalogo_associacao=False,
        id_associacao=None,
        back_url=back_url,
        formas_modo_contexto=modo_fp,
    )


@bp_financeiro.route("/mensalidades/planos")
@login_required
def lista_planos_mensalidades():
    """Lista planos de mensalidade (cadastro)."""
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, nome, valor, COALESCE(aplicar_juros_multas, 0) AS aplicar_juros_multas FROM mensalidades WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
            (academia_id,),
        )
    except Exception:
        cur.execute(
            "SELECT id, nome, valor FROM mensalidades WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
            (academia_id,),
        )
    mensalidades = filtrar_planos(cur, cur.fetchall(), academia_id)
    conn.close()
    return render_template(
        "financeiro/mensalidades/lista_planos_mensalidades.html",
        mensalidades=mensalidades,
        academia_id=academia_id,
    )


def _marcar_atrasadas_global():
    """Marca como 'atrasado' todas as mensalidades pendentes vencidas (todas as academias). Retorna a quantidade."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE mensalidade_aluno SET status = 'atrasado' WHERE status = 'pendente' AND data_vencimento < CURDATE()"
        )
        n = cur.rowcount or 0
        conn.commit()
        return n
    except Exception:
        conn.rollback()
        return 0
    finally:
        conn.close()


def _gerar_mensalidades_mes(academia_id, ano, mes):
    """Gera as mensalidades do mês para alunos ATIVOS, replicando a última cobrança não cancelada
    de cada um (mesmo plano, turma, valor e dia de vencimento). Pula quem já tem cobrança não
    cancelada no mês alvo. Retorna (geradas, pulados)."""
    import calendar
    from mysql.connector.errors import IntegrityError
    from utils import multimodalidade as mmod
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    geradas = 0
    pulados = 0
    _snapshot_cache = {}
    try:
        ultimo_dia = calendar.monthrange(ano, mes)[1]
        # Escopo por academia = academia do PLANO (mensalidades.id_academia), não a
        # academia principal do aluno. Assim um aluno vinculado a mais de uma academia
        # gera cobrança em cada academia onde tem plano, sem misturar. Inclui alunos
        # vinculados (alunos_academias), não só os que têm esta como principal.
        _trecho_al, _al_params = filtro_alunos_da_academia(academia_id, alias="a")
        # O dia salvo no aluno manda (foi escolhido em "alterar vencimento");
        # sem ele, vale o da última cobrança, como sempre foi.
        _col_dia = "a.dia_vencimento" if _tem_coluna(cur, "alunos", "dia_vencimento") else "NULL"
        # O ajuste proporcional é de uma vez só (mudança de vencimento): sai do
        # valor antes de replicar, senão os dias extras entrariam todo mês.
        _col_aj = ("COALESCE(ma.ajuste_proporcional, 0)"
                   if _tem_coluna(cur, "mensalidade_aluno", "ajuste_proporcional") else "0")
        # Pacote padrão do aluno (trocado no modal de baixa): vale a partir da
        # próxima geração. Só entra se ainda for um plano ativo desta academia.
        if _tem_coluna(cur, "alunos", "plano_mensalidade_id"):
            _join_plano = ("""LEFT JOIN mensalidades mp ON mp.id = a.plano_mensalidade_id
                                   AND mp.id_academia = m.id_academia
                                   AND COALESCE(mp.ativo, 1) = 1""")
            _col_plano = "mp.id AS plano_aluno_id, mp.valor AS plano_aluno_valor"
        else:
            _join_plano = ""
            _col_plano = "NULL AS plano_aluno_id, NULL AS plano_aluno_valor"
        cur.execute(
            f"""
            SELECT ma.aluno_id, ma.mensalidade_id, ma.turma_id, ma.valor,
                   DAY(ma.data_vencimento) AS dia, {_col_dia} AS dia_aluno,
                   {_col_aj} AS ajuste_proporcional, {_col_plano}
            FROM mensalidade_aluno ma
            JOIN alunos a ON a.id = ma.aluno_id
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            {_join_plano}
            WHERE {_trecho_al} AND a.status = 'ativo'
              AND ma.status <> 'cancelado' AND m.id_academia = %s
              AND ma.id = (SELECT ma2.id FROM mensalidade_aluno ma2
                           JOIN mensalidades m2 ON m2.id = ma2.mensalidade_id
                           WHERE ma2.aluno_id = ma.aluno_id AND ma2.status <> 'cancelado'
                                 AND m2.id_academia = %s
                           ORDER BY ma2.data_vencimento DESC, ma2.id DESC LIMIT 1)
            """,
            (*_al_params, academia_id, academia_id),
        )
        templates = cur.fetchall()
        for t in templates:
            dia = min(int(t.get("dia_aluno") or t.get("dia") or 1), ultimo_dia)
            venc = date(ano, mes, dia)
            valor_mes = Decimal(str(t["valor"] or 0)) - Decimal(str(t.get("ajuste_proporcional") or 0))
            if valor_mes < 0:
                valor_mes = Decimal("0")
            # Trocou de pacote: daqui pra frente vale o preço do pacote novo, e
            # não o valor herdado da cobrança anterior (que era do pacote antigo).
            plano_id = t["mensalidade_id"]
            if t.get("plano_aluno_id") and t["plano_aluno_id"] != plano_id:
                plano_id = t["plano_aluno_id"]
                valor_mes = Decimal(str(t.get("plano_aluno_valor") or 0))
            # A checagem cobre os dois pacotes: no mês da troca o aluno pode já
            # ter cobrança pelo antigo, e ela não pode virar uma segunda cobrança.
            cur.execute(
                """SELECT 1 FROM mensalidade_aluno
                   WHERE aluno_id=%s AND mensalidade_id IN (%s, %s) AND status<>'cancelado'
                     AND YEAR(data_vencimento)=%s AND MONTH(data_vencimento)=%s LIMIT 1""",
                (t["aluno_id"], plano_id, t["mensalidade_id"], ano, mes),
            )
            if cur.fetchone():
                pulados += 1
                continue

            # Desconto integral (valor final = 0): nada a pagar, já nasce PAGA.
            ma_calc = {
                "valor": valor_mes,
                "mensalidade_id": plano_id,
                "id_academia": academia_id,
                "data_vencimento": venc,
            }
            _vi, _vd, valor_final, _dn = _valor_com_desconto(
                ma_calc, t["aluno_id"], academia_id, hoje=venc)
            isenta = float(valor_final or 0) <= 0

            if isenta:
                status_ins, stpag, dt_pag, valor_pago = "pago", "pago", venc, 0
            else:
                status_ins, stpag, dt_pag, valor_pago = "pendente", "pendente", None, None

            # A cobrança nasce amarrada ao contrato quando existe um. O valor e
            # a data continuam saindo da mesma regra de antes — o que o contrato
            # acrescenta é competência, retrato do pacote e a trava de
            # duplicidade no banco.
            contrato_id = competencia = snap_nome = snap_mods = None
            try:
                contrato = mmod.contrato_do_aluno(cur, t["aluno_id"], academia_id, plano_id)
                if contrato:
                    contrato_id = contrato["id"]
                    competencia = mmod.competencia_de(venc)
                    if plano_id not in _snapshot_cache:
                        _snapshot_cache[plano_id] = mmod.snapshot_do_plano(cur, plano_id)
                    snap_nome, snap_mods = _snapshot_cache[plano_id]
            except Exception:
                contrato_id = competencia = snap_nome = snap_mods = None

            colunas = ["mensalidade_id", "aluno_id", "data_vencimento", "valor",
                       "status", "status_pagamento", "data_pagamento", "valor_pago"]
            valores = [plano_id, t["aluno_id"], venc, valor_mes,
                       status_ins, stpag, dt_pag, valor_pago]
            if t.get("turma_id"):
                colunas.insert(2, "turma_id")
                valores.insert(2, t["turma_id"])
            if contrato_id:
                colunas += ["contrato_id", "competencia",
                            "snapshot_pacote_nome", "snapshot_modalidades"]
                valores += [contrato_id, competencia, snap_nome, snap_mods]

            try:
                cur.execute(
                    "INSERT INTO mensalidade_aluno (%s) VALUES (%s)"
                    % (", ".join(colunas), ", ".join(["%s"] * len(colunas))),
                    tuple(valores))
            except IntegrityError:
                # A trava do banco recusou uma segunda cobrança do mesmo
                # contrato na mesma competência. É exatamente o que ela existe
                # para fazer: conta como pulado e a geração segue.
                pulados += 1
                continue
            geradas += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # Famílias que pagam junto: monta a cobrança única do mês logo depois de
    # gerar as mensalidades, para o lembrete já sair só pelo grupo. Best-effort:
    # falha aqui não invalida as mensalidades, que é o que importa.
    try:
        from utils.cobranca_familia import montar_grupos_do_mes
        montar_grupos_do_mes(academia_id, ano, mes)
    except Exception as e:
        current_app.logger.error(
            f"Cobrança familiar: montagem dos grupos falhou (academia {academia_id}, {mes:02d}/{ano}): {e}",
            exc_info=True)
    return geradas, pulados


@bp_financeiro.route("/cron/rotina-diaria", methods=["GET"])
def cron_rotina_diaria():
    """Rotina diária (cron com token): marca atrasadas e, no dia 1 (ou com ?gerar=1),
    gera as mensalidades do mês para todas as academias.
    Uso: GET /financeiro/cron/rotina-diaria?token=SEU_TOKEN[&gerar=1]"""
    from utils.aniversariantes_push_diario import validar_token_cron
    ok, err = validar_token_cron(request.args.get("token"))
    if not ok:
        return jsonify({"ok": False, "msg": err}), 403

    atrasadas = _marcar_atrasadas_global()

    hoje = date.today()
    gerar = request.args.get("gerar") == "1" or hoje.day == 1
    geradas = 0
    academias_processadas = 0
    sumup_cobradas = 0
    if gerar:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id FROM academias")
        ids = [r[0] for r in cur.fetchall()]
        conn.close()
        for aid in ids:
            try:
                g, _p = _gerar_mensalidades_mes(aid, hoje.year, hoje.month)
                geradas += g
                academias_processadas += 1
            except Exception as e:
                current_app.logger.error(f"Cron gerar mensalidades academia {aid}: {e}")
            # SumUp: recorrência por cartão salvo exige que NÓS iniciemos a cobrança
            # (o gateway não faz débito automático). Dispara após gerar as mensalidades.
            try:
                sumup_cobradas += _cobrar_sumup_recorrentes(aid)
            except Exception as e:
                current_app.logger.error(f"Cron SumUp recorrente academia {aid}: {e}")
    return jsonify({
        "ok": True,
        "atrasadas_marcadas": atrasadas,
        "mensalidades_geradas": geradas,
        "academias_processadas": academias_processadas,
        "sumup_recorrentes_cobradas": sumup_cobradas,
    })


@bp_financeiro.route("/mensalidades/gerar-mes", methods=["POST"])
@login_required
def gerar_mensalidades_mes_manual():
    """Gera manualmente as mensalidades do mês para os alunos ativos da academia atual."""
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("financeiro.painel_mensalidades"))
    hoje = date.today()
    mes = request.form.get("mes", type=int) or hoje.month
    ano = request.form.get("ano", type=int) or hoje.year
    if not (1 <= mes <= 12):
        mes = hoje.month
    if ano < 2000 or ano > 2100:
        ano = hoje.year
    try:
        geradas, pulados = _gerar_mensalidades_mes(academia_id, ano, mes)
        flash(
            f"{geradas} mensalidade(s) gerada(s) para {mes:02d}/{ano}. "
            + (f"{pulados} aluno(s) já tinham cobrança no mês." if pulados else ""),
            "success" if geradas else "info",
        )
    except Exception as e:
        flash(f"Erro ao gerar mensalidades: {e}", "danger")
    return redirect(url_for("financeiro.painel_mensalidades", academia_id=academia_id))


def _cobrar_sumup_recorrentes(academia_id):
    """Dispara a cobrança mensal das assinaturas SumUp ATIVAS da academia (cartão salvo).
    Diferente de Asaas/Mercado Pago (débito automático pelo gateway), a SumUp exige que
    NÓS iniciemos a cobrança do cartão tokenizado. Para cada assinatura ativa com uma
    mensalidade em aberto, cobra e, se aprovada, dá baixa. Best-effort (logado)."""
    cfg = _gateway_config_academia(academia_id) or {}
    if not (_gateway_tem_recorrencia(cfg, "sumup")):
        return 0
    cli = _sumup_client(cfg)
    if not cli:
        return 0
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cobradas = 0
    try:
        cur.execute(
            """SELECT s.aluno_id, s.subscription_id, s.valor
               FROM assinaturas_recorrentes s
               WHERE s.gateway='sumup' AND s.status='ativa' AND s.id_academia=%s""",
            (academia_id,),
        )
        assinaturas = cur.fetchall()
        for s in assinaturas:
            # Mensalidade em aberto mais antiga do aluno
            cur.execute(
                """SELECT ma.id, ma.valor FROM mensalidade_aluno ma
                   WHERE ma.aluno_id=%s AND ma.status IN ('pendente','atrasado')
                   ORDER BY ma.data_vencimento ASC, ma.id ASC LIMIT 1""",
                (s["aluno_id"],),
            )
            ma = cur.fetchone()
            if not ma:
                continue
            valor = float(ma.get("valor") or s.get("valor") or 0)
            if valor <= 0:
                continue
            try:
                res = cli.cobrar_recorrente(
                    s["subscription_id"], valor, "Mensalidade (recorrente)",
                    f"assinatura-{s['aluno_id']}",
                )
                if str(res.get("status") or "").upper() == "PAID":
                    _baixar_mensalidade_recorrente(s["aluno_id"], valor, "SumUp")
                    cobradas += 1
            except Exception as e:
                current_app.logger.error(f"SumUp recorrente aluno {s['aluno_id']}: {e}")
    finally:
        conn.close()
    return cobradas


@bp_financeiro.route("/mensalidades/cadastrar", methods=["GET", "POST"])
@login_required
def cadastrar_mensalidade():
    """Cadastrar novo plano de mensalidade."""
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()
    ids = _get_academias_ids()

    if request.method == "POST":
        nome = (request.form.get("nome") or "").strip()
        descricao = (request.form.get("descricao") or "").strip() or None
        valor_str = request.form.get("valor") or ""
        id_acad = request.form.get("id_academia", type=int) or academia_id
        if id_acad not in ids:
            id_acad = academia_id
        aplicar_juros = 1 if "1" in request.form.getlist("aplicar_juros_multas") else 0
        ativo = 1 if "1" in request.form.getlist("ativo") else 0

        if not nome:
            flash("Informe o nome do plano.", "danger")
            return render_template("financeiro/mensalidades/cadastrar_mensalidade.html", academias=academias, academia_id=academia_id)
        valor = _parse_valor(valor_str)
        if valor is None or valor < 0:
            flash("Informe um valor válido.", "danger")
            return render_template("financeiro/mensalidades/cadastrar_mensalidade.html", academias=academias, academia_id=academia_id)

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            try:
                cur.execute(
                    """INSERT INTO mensalidades (nome, descricao, valor, id_academia, ativo, aplicar_juros_multas, percentual_multa_mes, percentual_juros_dia)
                       VALUES (%s, %s, %s, %s, %s, %s, 2.00, 0.0333)""",
                    (nome, descricao, valor, id_acad, ativo, aplicar_juros),
                )
            except Exception as col_err:
                if "aplicar_juros_multas" in str(col_err) or "Unknown column" in str(col_err):
                    cur.execute(
                        "INSERT INTO mensalidades (nome, descricao, valor, id_academia, ativo) VALUES (%s, %s, %s, %s, %s)",
                        (nome, descricao, valor, id_acad, ativo),
                    )
                else:
                    raise
            conn.commit()
            conn.close()
            flash("Plano de mensalidade cadastrado com sucesso.", "success")
            return redirect(url_for("financeiro.lista_planos_mensalidades", academia_id=academia_id))
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            flash(f"Erro ao salvar: {e}", "danger")
            return render_template("financeiro/mensalidades/cadastrar_mensalidade.html", academias=academias, academia_id=academia_id)

    return render_template("financeiro/mensalidades/cadastrar_mensalidade.html", academias=academias, academia_id=academia_id)


@bp_financeiro.route("/mensalidades/editar/<int:mensalidade_id>", methods=["GET", "POST"])
@login_required
def editar_mensalidade(mensalidade_id):
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()
    ids = _get_academias_ids()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    ph = ",".join(["%s"] * len(ids))
    try:
        cur.execute(
            f"""SELECT id, nome, descricao, valor, id_academia, ativo,
               COALESCE(aplicar_juros_multas, 0) AS aplicar_juros_multas,
               COALESCE(percentual_multa_mes, 2) AS percentual_multa_mes,
               COALESCE(percentual_juros_dia, 0.0333) AS percentual_juros_dia
               FROM mensalidades WHERE id = %s AND id_academia IN ({ph})""",
            (mensalidade_id,) + tuple(ids),
        )
    except Exception:
        cur.execute(
            f"SELECT id, nome, descricao, valor, id_academia, ativo FROM mensalidades WHERE id = %s AND id_academia IN ({ph})",
            (mensalidade_id,) + tuple(ids),
        )
    mensalidade = cur.fetchone()
    conn.close()

    if not mensalidade:
        flash("Mensalidade não encontrada.", "warning")
        return redirect(url_for("financeiro.lista_planos_mensalidades", academia_id=academia_id))

    if mensalidade and "aplicar_juros_multas" not in mensalidade:
        mensalidade["aplicar_juros_multas"] = 0

    if request.method == "POST":
        nome = (request.form.get("nome") or "").strip()
        descricao = (request.form.get("descricao") or "").strip() or None
        valor_str = request.form.get("valor") or ""
        id_acad = request.form.get("id_academia", type=int) or mensalidade.get("id_academia") or academia_id
        if id_acad not in ids:
            id_acad = academia_id
        aplicar_juros = 1 if "1" in request.form.getlist("aplicar_juros_multas") else 0
        ativo = 1 if "1" in request.form.getlist("ativo") else 0

        if not nome:
            flash("Informe o nome do plano.", "danger")
            mensalidade["nome"] = request.form.get("nome")
            mensalidade["descricao"] = request.form.get("descricao")
            mensalidade["valor"] = valor_str
            return render_template("financeiro/mensalidades/editar_mensalidade.html", mensalidade=mensalidade, academias=academias, academia_id=academia_id)
        valor = _parse_valor(valor_str)
        if valor is None or valor < 0:
            flash("Informe um valor válido.", "danger")
            mensalidade["nome"] = nome
            mensalidade["descricao"] = descricao
            mensalidade["valor"] = valor_str
            return render_template("financeiro/mensalidades/editar_mensalidade.html", mensalidade=mensalidade, academias=academias, academia_id=academia_id)

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            try:
                cur.execute(
                    """UPDATE mensalidades SET nome=%s, descricao=%s, valor=%s, id_academia=%s, ativo=%s,
                       aplicar_juros_multas=%s, percentual_multa_mes=2, percentual_juros_dia=0.0333
                       WHERE id=%s""",
                    (nome, descricao, valor, id_acad, ativo, aplicar_juros, mensalidade_id),
                )
            except Exception as col_err:
                if "aplicar_juros_multas" in str(col_err) or "Unknown column" in str(col_err):
                    cur.execute(
                        "UPDATE mensalidades SET nome=%s, descricao=%s, valor=%s, id_academia=%s, ativo=%s WHERE id=%s",
                        (nome, descricao, valor, id_acad, ativo, mensalidade_id),
                    )
                else:
                    raise
            conn.commit()
            conn.close()
            flash("Mensalidade atualizada.", "success")
            return redirect(url_for("financeiro.lista_planos_mensalidades", academia_id=academia_id))
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            flash(f"Erro ao atualizar: {e}", "danger")

    return render_template("financeiro/mensalidades/editar_mensalidade.html", mensalidade=mensalidade, academias=academias, academia_id=academia_id)
