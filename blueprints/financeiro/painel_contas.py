"""Painel do financeiro: contas, fluxo, extrato, conferência, fechamento,
controle, permissões e exportação ao contador. Mesmo blueprint (financeiro_painel)."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from flask import render_template, request, redirect, url_for, flash, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from blueprints.financeiro.routes import _get_academia_id
from utils import financeiro_core as fin
from utils.financeiro_diagnostico import diagnosticar
from utils.financeiro_migracao import migrar_academia
from .painel_cadastros import formas

from .painel import (  # noqa: F401  (compartilhado com painel.py)
    _ctx_base, _mes_ref, _sem_academia, _volta, bp_financeiro_painel, fmt_mes, fmt_moeda,
)


def _pode_gerir_financeiro():
    return (current_user.has_role("gestor_academia") or current_user.has_role("admin")
            or current_user.has_role("gestor_associacao"))


@bp_financeiro_painel.route("/contas")
@login_required
def contas():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        lista = fin.saldos_por_conta(cur, academia_id, so_ativas=False)
        total = sum((c["saldo"] for c in lista if c["ativo"]), Decimal("0"))
        cur.execute(
            """SELECT f.id, f.nome, f.id_conta_padrao, c.nome AS conta_nome
               FROM formas_pagamento f
               LEFT JOIN fin_contas c ON c.id = f.id_conta_padrao
               WHERE f.id_academia = %s AND COALESCE(f.ativo,1) = 1
               ORDER BY f.ordem, f.nome""",
            (academia_id,))
        formas = cur.fetchall()
        modo = fin.modo_controle(cur, academia_id)
    finally:
        conn.close()

    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="contas", contas=lista, total=total, formas=formas, modo=modo,
               pode_gerir=_pode_gerir_financeiro())
    return render_template("financeiro/painel/contas.html", **ctx)


@bp_financeiro_painel.route("/contas/nova", methods=["POST"])
@login_required
def contas_nova():
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para criar contas financeiras.", "danger")
        return _volta("financeiro_painel.contas", academia_id)

    nome = (request.form.get("nome") or "").strip()
    tipo = (request.form.get("tipo") or "outra").strip()
    if not nome:
        flash("Informe o nome da conta.", "warning")
        return _volta("financeiro_painel.contas", academia_id)
    try:
        saldo_inicial = Decimal((request.form.get("saldo_inicial") or "0").replace(",", "."))
    except InvalidOperation:
        saldo_inicial = Decimal("0")

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        fin.criar_conta(conn, cur, id_academia=academia_id, nome=nome, tipo=tipo,
                        saldo_inicial=saldo_inicial, data_saldo_inicial=date.today(),
                        usuario_id=current_user.id)
        conn.commit()
        flash(f"Conta {nome} criada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível criar a conta: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.contas", academia_id)


@bp_financeiro_painel.route("/contas/vincular-forma", methods=["POST"])
@login_required
def contas_vincular_forma():
    """Define em qual conta o dinheiro de cada forma de pagamento cai."""
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para alterar isso.", "danger")
        return _volta("financeiro_painel.contas", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        for chave, valor in request.form.items():
            if not chave.startswith("forma_"):
                continue
            forma_id = int(chave.split("_", 1)[1])
            cur.execute(
                """UPDATE formas_pagamento SET id_conta_padrao = %s
                   WHERE id = %s AND id_academia = %s""",
                (int(valor) if valor else None, forma_id, academia_id))
        conn.commit()
        flash("Contas de destino atualizadas.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível salvar: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.contas", academia_id)


@bp_financeiro_painel.route("/contas/transferir", methods=["POST"])
@login_required
def contas_transferir():
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para transferir entre contas.", "danger")
        return _volta("financeiro_painel.contas", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        valor = Decimal((request.form.get("valor") or "0").replace(".", "").replace(",", "."))
        fin.transferir(conn, cur, id_academia=academia_id,
                       id_conta_origem=request.form.get("origem", type=int),
                       id_conta_destino=request.form.get("destino", type=int),
                       valor=valor, data=date.today(),
                       descricao=(request.form.get("descricao") or "").strip() or None,
                       usuario_id=current_user.id)
        conn.commit()
        flash("Transferência registrada.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível transferir: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.contas", academia_id)


@bp_financeiro_painel.route("/fluxo")
@login_required
def fluxo():
    """Entradas x saídas do mês: o que entrou (receitas), o que saiu (despesas
    pagas) e o que ainda está previsto — a receber e a pagar."""
    from utils import despesas_pagamento as dp
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    # ?entradas=sem|<id forma>|todas abre a lista das entradas para ajustar a forma.
    filtro = (request.args.get("entradas") or "").strip()
    if filtro not in ("", "sem", "todas") and not filtro.isdigit():
        filtro = ""
    try:
        dados = dp.entradas_saidas(cur, academia_id, ano, mes)
        contas, formas = dp.contas_e_formas(cur, academia_id)
        lista_entradas = (dp.entradas_do_mes(cur, academia_id, dados["inicio"], dados["fim"],
                                             None if filtro == "todas" else filtro)
                          if filtro else None)
    finally:
        conn.close()
    sem_forma = next((f for f in dados["entradas_forma"] if not f["forma_id"]), None)
    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="fluxo", mes=mes, ano=ano, mes_chave=f"{ano:04d}-{mes:02d}",
               mes_label=fmt_mes(ano, mes), contas=contas, formas=formas,
               hoje_iso=date.today().isoformat(), voltar="fluxo",
               filtro_entradas=filtro, lista_entradas=lista_entradas, sem_forma=sem_forma, **dados)
    return render_template("financeiro/painel/fluxo.html", **ctx)


@bp_financeiro_painel.route("/receitas/<int:receita_id>/forma", methods=["POST"])
@login_required
def receita_forma(receita_id):
    """Ajusta a forma de pagamento de uma entrada (e, se ela está no caixa,
    move o lançamento para a conta da forma)."""
    from utils import despesas_pagamento as dp
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dp.trocar_forma_receita(conn, cur, receita_id, academia_id,
                                request.form.get("id_forma_pagamento", type=int),
                                usuario_id=current_user.id)
        conn.commit()
        flash("Forma de pagamento da entrada atualizada.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception:
        conn.rollback()
        current_app.logger.exception("forma da receita %s", receita_id)
        flash("Erro ao atualizar a forma de pagamento.", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.fluxo", academia_id, mes=request.form.get("mes_chave") or None,
                  entradas=request.form.get("entradas") or None)


@bp_financeiro_painel.route("/permissoes", methods=["GET", "POST"])
@login_required
def permissoes():
    """Quem da equipe vê o financeiro, dá baixa e estorna (MM-16).
    Só o gestor principal (ou admin) altera; ele mesmo tem tudo, sempre."""
    from utils import acesso_academia as acs
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not (current_user.has_role("admin") or acs.eh_principal(academia_id)):
        flash("Só o gestor principal define as permissões do financeiro.", "warning")
        return _volta("financeiro_painel.dashboard", academia_id)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        niveis = acs.tem_niveis_financeiro(cur)
        cols = ", ua.fin_baixar, ua.fin_estornar" if niveis else ", 1 AS fin_baixar, 1 AS fin_estornar"
        cur.execute(
            f"""SELECT u.id, u.nome, ua.gestor_principal, ua.acesso_financeiro {cols},
                       GROUP_CONCAT(DISTINCT r.chave) AS papeis
                FROM usuarios_academias ua
                JOIN usuarios u ON u.id = ua.usuario_id
                JOIN roles_usuario ru ON ru.usuario_id = ua.usuario_id
                     AND ru.academia_id IN (ua.academia_id, 0)
                JOIN roles r ON r.id = ru.role_id AND r.chave IN ('gestor_academia', 'professor')
                WHERE ua.academia_id = %s AND COALESCE(u.ativo, 1) = 1
                GROUP BY u.id, u.nome, ua.gestor_principal, ua.acesso_financeiro, fin_baixar, fin_estornar
                ORDER BY ua.gestor_principal DESC, u.nome""", (academia_id,))
        equipe = cur.fetchall()
        if request.method == "POST":
            mudou = 0
            for p in equipe:
                if p["gestor_principal"]:
                    continue
                ver = request.form.get(f"ver_{p['id']}") == "1"
                baixar = ver and request.form.get(f"baixar_{p['id']}") == "1"
                estornar = ver and request.form.get(f"estornar_{p['id']}") == "1"
                sets, params = ["acesso_financeiro = %s"], [int(ver)]
                if niveis:
                    sets += ["fin_baixar = %s", "fin_estornar = %s"]
                    params += [int(baixar), int(estornar)]
                cur.execute(f"UPDATE usuarios_academias SET {', '.join(sets)} WHERE usuario_id = %s AND academia_id = %s",
                            (*params, p["id"], academia_id))
                antes = (bool(p["acesso_financeiro"]), bool(p["fin_baixar"]), bool(p["fin_estornar"]))
                if antes != (ver, baixar if niveis else antes[1], estornar if niveis else antes[2]):
                    mudou += 1
                    fin.auditar(cur, academia_id, "usuarios_academias", p["id"], "permissoes_financeiro",
                                status_anterior=str(antes), status_novo=str((ver, baixar, estornar)),
                                usuario_id=current_user.id, detalhes=p["nome"])
            conn.commit()
            flash(f"Permissões salvas ({mudou} pessoa{'s' if mudou != 1 else ''} com mudança). "
                  "Valem a partir da próxima tela que cada um abrir.", "success")
            return _volta("financeiro_painel.permissoes", academia_id)
    finally:
        conn.close()
    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="permissoes", equipe=equipe, niveis=niveis)
    return render_template("financeiro/painel/permissoes.html", **ctx)


@bp_financeiro_painel.route("/conferencia")
@login_required
def conferencia():
    """O que não bate entre o gateway, as cobranças e o caixa (utils/conferencia_gateway.py)."""
    from utils import conferencia_gateway as cg
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dados = cg.pendencias(cur, academia_id)
        conn.commit()   # CREATE TABLE IF NOT EXISTS na primeira vez
    finally:
        conn.close()
    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="conferencia", dias_link_velho=cg.DIAS_LINK_VELHO, **dados)
    return render_template("financeiro/painel/conferencia.html", **ctx)


@bp_financeiro_painel.route("/exportar-contador")
@login_required
def exportar_contador():
    """Excel do movimento do mês para o contador (utils/exportacao_contabil.py).
    Período: ?mes=AAAA-MM (padrão o mês atual) ou ?inicio=&fim= (AAAA-MM-DD)."""
    from flask import Response
    from utils import exportacao_contabil as ex
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _pode_gerir_financeiro():
        flash("Só a gestão da academia exporta o financeiro.", "warning")
        return _volta("financeiro_painel.fluxo", academia_id)
    try:
        inicio = date.fromisoformat(request.args.get("inicio") or "")
        fim = date.fromisoformat(request.args.get("fim") or "")
    except ValueError:
        ano, mes = _mes_ref()
        inicio = date(ano, mes, 1)
        fim = date(ano + (mes == 12), mes % 12 + 1, 1) - timedelta(days=1)
    if fim < inicio:
        inicio, fim = fim, inicio
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
        nome = (cur.fetchone() or {}).get("nome") or ""
        conteudo, _ = ex.planilha(cur, academia_id, nome, inicio, fim)
    finally:
        conn.close()
    arq = f"financeiro-{inicio:%Y-%m-%d}-a-{fim:%Y-%m-%d}.xlsx"
    return Response(conteudo,
                    mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{arq}"'})


@bp_financeiro_painel.route("/extrato")
@login_required
def extrato():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    id_conta = request.args.get("conta", type=int)
    ano, mes = _mes_ref()
    inicio = date(ano, mes, 1)
    fim = date(ano + (mes == 12), (mes % 12) + 1, 1) - timedelta(days=1)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        lista_contas = fin.saldos_por_conta(cur, academia_id)
        # Quantos lançamentos cada conta teve NO MÊS. Sem isso, quem abre numa
        # conta parada vê "nenhuma movimentação" e conclui que o extrato está
        # quebrado — quando o dinheiro está na conta ao lado.
        try:
            cur.execute(
                """SELECT id_conta, COUNT(*) AS n FROM fin_lancamentos
                   WHERE id_academia = %s AND status = 'efetivado'
                     AND COALESCE(data_efetivacao, data_competencia) BETWEEN %s AND %s
                   GROUP BY id_conta""",
                (academia_id, inicio, fim),
            )
            _mov = {r["id_conta"]: r["n"] for r in cur.fetchall() or []}
        except Exception:
            _mov = {}
        for _c in lista_contas:
            _c["movimentos_mes"] = _mov.get(_c["id"], 0)
        # Abre numa conta que teve movimento no mês; só cai na primeira se
        # nenhuma teve.
        if not id_conta and lista_contas:
            _com_mov = [c for c in lista_contas if c["movimentos_mes"]]
            id_conta = (_com_mov or lista_contas)[0]["id"]
        dados = (fin.extrato(cur, academia_id, id_conta=id_conta, inicio=inicio, fim=fim)
                 if id_conta else
                 {"linhas": [], "saldo_inicial": Decimal("0"), "entradas": Decimal("0"),
                  "saidas": Decimal("0"), "saldo_final": Decimal("0")})
    finally:
        conn.close()

    # Fechamento do mês em foco (fin_fechamentos).
    conn = get_db_connection()
    try:
        _c = conn.cursor(dictionary=True)
        _c.execute("""SELECT f.*, u.nome AS fechado_por_nome FROM fin_fechamentos f
                      LEFT JOIN usuarios u ON u.id = f.fechado_por
                      WHERE f.id_academia = %s AND f.ano = %s AND f.mes = %s""", (academia_id, ano, mes))
        fechamento = _c.fetchone()
    finally:
        conn.close()
    pode_fechar = fim < date.today() and not (fechamento and fechamento["status"] == "fechado")

    ctx = _ctx_base(academia_id)
    ctx.update(fechamento=fechamento, pode_fechar=pode_fechar)
    ctx.update(fin_aba="extrato", contas=lista_contas, id_conta=id_conta,
               mes=mes, ano=ano, mes_chave=f"{ano:04d}-{mes:02d}",
               mes_label=fmt_mes(ano, mes), pode_gerir=_pode_gerir_financeiro(), **dados)
    return render_template("financeiro/painel/extrato.html", **ctx)


@bp_financeiro_painel.route("/fechamento", methods=["POST"])
@login_required
def fechamento():
    """Fecha ou reabre o mês (utils/financeiro_core.fechar_mes / reabrir_mes)."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref_form()
    if not _pode_gerir_financeiro():
        flash("Só a gestão da academia fecha ou reabre o mês.", "warning")
        return _volta("financeiro_painel.extrato", academia_id, mes=f"{ano:04d}-{mes:02d}")
    acao = request.form.get("acao")
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if acao == "fechar":
            total = fin.fechar_mes(conn, cur, academia_id, ano, mes, usuario_id=current_user.id)
            flash(f"{mes:02d}/{ano} fechado. Saldo das contas no fim do mês: {fmt_moeda(total)}. "
                  "Nada mais entra, sai ou é estornado com data nesse mês.", "success")
        elif acao == "reabrir":
            fin.reabrir_mes(conn, cur, academia_id, ano, mes, request.form.get("motivo"),
                            usuario_id=current_user.id)
            flash(f"{mes:02d}/{ano} reaberto. O motivo ficou registrado.", "success")
        conn.commit()
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.extrato", academia_id, mes=f"{ano:04d}-{mes:02d}")


def _mes_ref_form():
    bruto = (request.form.get("mes") or "").strip()
    try:
        return int(bruto[:4]), int(bruto[5:7])
    except ValueError:
        return _mes_ref()


@bp_financeiro_painel.route("/controle", methods=["GET", "POST"])
@login_required
def controle():
    """Configuração do nível do controle financeiro, com o diagnóstico do legado."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    if request.method == "POST":
        if not _pode_gerir_financeiro():
            flash("Você não tem permissão para alterar o controle financeiro.", "danger")
            return _volta("financeiro_painel.controle", academia_id)

        acao = request.form.get("acao")
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            if acao == "preparar_contas":
                r = fin.preparar_contas(conn, cur, academia_id, usuario_id=current_user.id)
                conn.commit()
                flash(f"{len(r['criadas'])} conta(s) criada(s) e "
                      f"{len(r['vinculadas'])} forma(s) de pagamento vinculada(s).", "success")
            elif acao == "importar_legado":
                conn.close()
                r = migrar_academia(academia_id, usuario_id=current_user.id, simular=False)
                flash(f"{r['receitas']} receita(s) e {r['despesas']} despesa(s) "
                      "espelhadas no razão.", "success")
                return _volta("financeiro_painel.controle", academia_id)
            elif acao == "modo":
                novo = request.form.get("modo")
                if novo == fin.MODO_TOTAL:
                    conn.close()
                    diag = diagnosticar(academia_id)
                    if not diag["pode_ativar_total"]:
                        flash("Resolva as pendências abaixo antes de ativar o Controle Total.",
                              "warning")
                        return _volta("financeiro_painel.controle", academia_id)
                    conn = get_db_connection()
                    cur = conn.cursor(dictionary=True)
                fin.definir_modo(conn, cur, academia_id, novo, usuario_id=current_user.id)
                conn.commit()
                flash(f"Controle financeiro agora está em modo {novo}.", "success")
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            flash(f"Não foi possível concluir: {e}", "danger")
        finally:
            try:
                conn.close()
            except Exception:
                pass
        return _volta("financeiro_painel.controle", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        modo = fin.modo_controle(cur, academia_id)
        total = fin.saldo_total(cur, academia_id)
    finally:
        conn.close()

    diag = diagnosticar(academia_id)
    previa = migrar_academia(academia_id, simular=True) if diag["contas_cadastradas"] else None

    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="controle", modo=modo, diagnostico=diag, previa=previa,
               saldo_total=total, pode_gerir=_pode_gerir_financeiro())
    return render_template("financeiro/painel/controle.html", **ctx)


@bp_financeiro_painel.route("/extrato/<int:lanc_id>/conta", methods=["POST"])
@login_required
def extrato_reatribuir(lanc_id):
    """Corrige a conta de um lançamento — o vínculo que o histórico não tinha."""
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para alterar lançamentos.", "danger")
        return _volta("financeiro_painel.extrato", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # O lançamento tem de ser da academia em contexto.
        cur.execute("SELECT id_academia FROM fin_lancamentos WHERE id = %s", (lanc_id,))
        dono = cur.fetchone()
        if not dono or int(dono["id_academia"]) != int(academia_id):
            flash("Lançamento não encontrado nesta academia.", "danger")
            return _volta("financeiro_painel.extrato", academia_id)

        fin.reatribuir_conta(conn, cur, lanc_id, request.form.get("conta", type=int),
                             motivo=(request.form.get("motivo") or "").strip() or None,
                             usuario_id=current_user.id)
        conn.commit()
        flash("Conta do lançamento corrigida.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível corrigir: {e}", "danger")
    finally:
        conn.close()
    return redirect(request.referrer
                    or url_for("financeiro_painel.extrato", academia_id=academia_id))
