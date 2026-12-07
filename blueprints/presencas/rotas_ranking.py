"""Ranking de frequência (página e detalhe). Mesmo blueprint de presenças."""
from flask import render_template, request, redirect, url_for, flash, session
from flask_login import login_required, current_user
from config import get_db_connection
from utils.multimodalidade import sql_turmas_da_academia
from utils.ranking_frequencia import SQL_MATRICULADO_NA_TURMA_DA_PRESENCA
from datetime import date, datetime, timedelta

from .presencas import (  # noqa: F401  (compartilhado com presencas.py)
    _get_academias_presenca, _get_todos_professor_ids, bp_presencas,
)


def _parse_ranking_frequencia_args():
    """Query string: mes, ano, turma_id, page, per_page, tipo_filtro."""
    hoje = date.today()
    mes = request.args.get("mes", type=int)
    if mes is None:
        mes = hoje.month
    ano = request.args.get("ano", type=int)
    if ano is None:
        ano = hoje.year
    mes = max(1, min(12, mes))
    ano = max(2000, min(2100, ano))
    turma_id = request.args.get("turma_id", type=int)
    page = request.args.get("page", type=int) or 1
    per_page = request.args.get("per_page", type=int) or 1
    if per_page not in (1, 3, 6, 12):
        per_page = 1
    page = max(1, page)
    tipo_filtro = request.args.get("tipo_filtro", "mes")
    if tipo_filtro not in ("mes", "ano", "periodo"):
        tipo_filtro = "mes"
    return mes, ano, turma_id, page, per_page, tipo_filtro


def _ordem_ranking_pedida(tipo_filtro):
    """Critério da classificação: o da URL, ou o padrão do tipo de período."""
    from utils.ranking_frequencia import ORDENS_RANKING, ordem_ranking_padrao

    pedido = (request.args.get("ordenar") or "").strip()
    return pedido if pedido in ORDENS_RANKING else ordem_ranking_padrao(tipo_filtro)


def _parse_intervalo_datas_ranking():
    """Opcional: data_inicio e data_fim (YYYY-MM-DD). Retorna (date, date) ou (None, None)."""
    di_s = (request.args.get("data_inicio") or "").strip()
    df_s = (request.args.get("data_fim") or "").strip()
    if len(di_s) < 10 or len(df_s) < 10:
        return None, None
    try:
        di = datetime.strptime(di_s[:10], "%Y-%m-%d").date()
        df = datetime.strptime(df_s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None, None
    if di > df:
        return None, None
    if (df - di).days > 400:
        df = di + timedelta(days=400)
    return di, df


def _turmas_com_presenca_ids(cursor, turma_ids, mes, ano, tipo_filtro, di=None, df=None):
    """Retorna set de turma_ids que têm ao menos uma presença no período selecionado."""
    if not turma_ids:
        return set()
    ph = ",".join(["%s"] * len(turma_ids))
    if tipo_filtro == "ano":
        where = f"YEAR(p.data_presenca) = %s AND COALESCE(p.turma_id, a.TurmaID) IN ({ph})"
        params = (ano,) + tuple(turma_ids)
    elif tipo_filtro == "periodo" and di and df:
        where = f"p.data_presenca BETWEEN %s AND %s AND COALESCE(p.turma_id, a.TurmaID) IN ({ph})"
        params = (di, df) + tuple(turma_ids)
    else:
        where = f"MONTH(p.data_presenca) = %s AND YEAR(p.data_presenca) = %s AND COALESCE(p.turma_id, a.TurmaID) IN ({ph})"
        params = (mes, ano) + tuple(turma_ids)
    cursor.execute(
        f"SELECT DISTINCT COALESCE(p.turma_id, a.TurmaID) AS tid "
        f"FROM presencas p INNER JOIN alunos a ON a.id = p.aluno_id "
        f"WHERE p.presente = 1 AND {where} AND {SQL_MATRICULADO_NA_TURMA_DA_PRESENCA}",
        params,
    )
    return {r["tid"] for r in cursor.fetchall()}


def _paginar_ranking_turmas(items, page, per_page):
    total = len(items)
    if total == 0:
        return [], 1, 0
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(1, page), total_pages)
    start = (page - 1) * per_page
    return items[start : start + per_page], total_pages, total


def _ranking_frequencia_query_url(**updates):
    from urllib.parse import urlencode

    p = request.args.to_dict(flat=True)
    for k, v in updates.items():
        if v is None or v == "":
            p.pop(k, None)
        else:
            p[k] = str(v)
    q = urlencode(sorted(p.items()))
    base = url_for("presencas.ranking_frequencia_pagina")
    return f"{base}?{q}" if q else base


def _ranking_frequencia_detalhe_query_url(**updates):
    from urllib.parse import urlencode

    p = request.args.to_dict(flat=True)
    for k, v in updates.items():
        if v is None or v == "":
            p.pop(k, None)
        else:
            p[k] = str(v)
    q = urlencode(sorted(p.items()))
    base = url_for("presencas.ranking_frequencia_detalhe")
    return f"{base}?{q}" if q else base


@bp_presencas.route("/presencas/ranking-frequencia", methods=["GET"])
@login_required
def ranking_frequencia_pagina():
    """Ranking de frequência do período (mês, ano ou intervalo), filtrável por turma.

    Academia e professor veem o ranking único, por frequência, no shell novo
    (`ranking_frequencia.html`). O aluno continua no pódio por turma da tela
    antiga (`ranking_frequencia_aluno.html`), que roda no layout dele.
    """
    from urllib.parse import urlencode

    from utils.ranking_frequencia import ranking_frequencia_por_turmas

    mes_sel, ano_sel, turma_filtro, page, per_page, tipo_filtro = _parse_ranking_frequencia_args()
    di, df = _parse_intervalo_datas_ranking()
    modo = session.get("modo_painel") or ""
    destaque_aluno_id = None
    academia_id = None
    academia = None
    academias = []
    back_url = url_for("painel.home")
    periodo_aviso = None

    def _filtrar_turmas_dd(cursor, turmas_info):
        """Retorna apenas turmas que têm presença no período atual."""
        all_ids = [t["TurmaID"] for t in turmas_info if t.get("TurmaID")]
        ids_com_presenca = _turmas_com_presenca_ids(cursor, all_ids, mes_sel, ano_sel, tipo_filtro, di, df)
        return [t for t in turmas_info if t.get("TurmaID") in ids_com_presenca]

    def _opcoes_periodo():
        """Anos e meses dos seletores, mais o que veio na URL em modo período."""
        from utils.ranking_frequencia import MES_COMPLETO

        hoje = date.today()
        return {
            "ano_min": hoje.year - 8,
            "ano_max": hoje.year + 1,
            "anos_opts": list(range(hoje.year - 8, hoje.year + 2)),
            "meses_opts": [(i, MES_COMPLETO[i].capitalize()) for i in range(1, 13)],
            "data_inicio_val": (request.args.get("data_inicio") or "").strip()[:10],
            "data_fim_val": (request.args.get("data_fim") or "").strip()[:10],
            "mes_atual": hoje.month,
            "ano_atual": hoje.year,
        }

    def _render_geral(cur, turmas_query, turmas_info_full, turma_sel_val):
        """Tela da academia/professor: ranking único do período, por frequência."""
        from utils.ranking_frequencia import ranking_frequencia_geral

        ordenar = _ordem_ranking_pedida(tipo_filtro)
        ranking = ranking_frequencia_geral(
            cur,
            turmas_query,
            tipo=tipo_filtro,
            mes=mes_sel,
            ano=ano_sel,
            data_inicio=di,
            data_fim=df,
            ordenar=ordenar,
        )
        return render_template(
            "presencas/ranking_frequencia.html",
            ranking=ranking,
            ordenar=ordenar,
            turmas_opcoes=_filtrar_turmas_dd(cur, turmas_info_full),
            turma_sel=turma_sel_val,
            tipo_filtro=tipo_filtro,
            mes_sel=mes_sel,
            ano_sel=ano_sel,
            destaque_aluno_id=destaque_aluno_id,
            academia=academia,
            academia_id=academia_id,
            academias=academias or [],
            back_url=back_url,
            **_opcoes_periodo(),
        )

    def _render(ranking_slice, total_pages, total_turmas, turmas_dd, turma_sel_val, completo_slice=None):
        from utils.ranking_frequencia import MES_COMPLETO

        pag = {
            "page": page,
            "total_pages": total_pages,
            "total_turmas": total_turmas,
            "per_page": per_page,
            "has_prev": page > 1 and total_pages > 1,
            "has_next": page < total_pages,
            "url_prev": _ranking_frequencia_query_url(page=page - 1) if page > 1 else None,
            "url_next": _ranking_frequencia_query_url(page=page + 1) if page < total_pages else None,
        }
        hoje = date.today()
        ano_min = hoje.year - 8
        ano_max = hoje.year + 1
        anos_opts = list(range(ano_min, ano_max + 1))
        meses_opts = [(i, MES_COMPLETO[i].capitalize()) for i in range(1, 13)]
        data_inicio_val = (request.args.get("data_inicio") or "").strip()[:10]
        data_fim_val = (request.args.get("data_fim") or "").strip()[:10]

        # Para cada turma, montar lista unificada com um único ranking/podio
        turmas_unificadas = []
        for i, bl in enumerate(ranking_slice or []):
            cb = (completo_slice or [])[i] if completo_slice and i < len(completo_slice) else None
            if tipo_filtro == "ano":
                top3 = bl.get("top3_ano", [])
                alunos = cb.get("alunos_ano", []) if cb else []
                rotulo = f"Ano {bl.get('ano_rotulo', ano_sel)}"
            else:
                top3 = bl.get("top3_mes", [])
                alunos = cb.get("alunos_periodo", []) if cb else []
                rotulo = bl.get("mes_rotulo", "")
            turmas_unificadas.append({
                "turma_id": bl.get("turma_id"),
                "turma_nome": bl.get("turma_nome"),
                "rotulo": rotulo,
                "top3": top3,
                "alunos": alunos,
            })

        return render_template(
            "presencas/ranking_frequencia_aluno.html",
            turmas_ranking=turmas_unificadas,
            destaque_aluno_id=destaque_aluno_id,
            academia_id=academia_id,
            academias=academias or [],
            back_url=back_url,
            mes_sel=mes_sel,
            ano_sel=ano_sel,
            turma_sel=turma_sel_val,
            turmas_opciones=turmas_dd or [],
            pagination=pag,
            ano_min=ano_min,
            ano_max=ano_max,
            anos_opts=anos_opts,
            meses_opts=meses_opts,
            per_page_sel=per_page,
            data_inicio_val=data_inicio_val,
            data_fim_val=data_fim_val,
            tipo_filtro=tipo_filtro,
            periodo_aviso=periodo_aviso,
            mes_atual=hoje.month,
            ano_atual=hoje.year,
        )

    # --- Aluno ---
    if modo == "aluno":
        if not (current_user.has_role("aluno") or current_user.has_role("admin")):
            flash("Acesso restrito.", "danger")
            return redirect(url_for("painel.home"))
        from blueprints.aluno.painel import _get_aluno

        aluno = _get_aluno()
        if not aluno:
            flash("Aluno não encontrado para este usuário.", "warning")
            return redirect(url_for("painel.home"))
        destaque_aluno_id = aluno.get("id")
        back_url = url_for("painel_aluno.meu_perfil")

        db = get_db_connection()
        cur = db.cursor(dictionary=True)
        try:
            ids = set()
            if aluno.get("TurmaID"):
                ids.add(aluno["TurmaID"])
            cur.execute("SELECT TurmaID FROM aluno_turmas WHERE aluno_id = %s", (aluno["id"],))
            for r in cur.fetchall():
                if r.get("TurmaID"):
                    ids.add(r["TurmaID"])
            if not ids:
                return _render([], 1, 0, [], None)
            ph = ",".join(["%s"] * len(ids))
            cur.execute(
                f"SELECT TurmaID, Nome FROM turmas WHERE TurmaID IN ({ph}) ORDER BY Nome",
                tuple(ids),
            )
            turmas_info_full = cur.fetchall()
            allowed_turma_ids = {t["TurmaID"] for t in turmas_info_full}
            turmas_query = list(turmas_info_full)
            turma_sel_val = turma_filtro
            if turma_filtro and turma_filtro in allowed_turma_ids:
                turmas_query = [t for t in turmas_query if t["TurmaID"] == turma_filtro]
            else:
                turma_sel_val = None

            # O aluno tem poucas turmas: mostra todas de uma vez.
            if "per_page" not in request.args:
                per_page = 12

            # No começo do mês o mês corrente ainda não tem chamada, e a tela
            # abria com o pódio vazio. Sem mês pedido na URL, cai no último
            # mês que teve presença nas turmas do aluno.
            if (
                tipo_filtro == "mes"
                and "mes" not in request.args
                and not _turmas_com_presenca_ids(cur, list(allowed_turma_ids), mes_sel, ano_sel, "mes")
            ):
                cur.execute(
                    f"SELECT MAX(p.data_presenca) AS ultima "
                    f"FROM presencas p INNER JOIN alunos a ON a.id = p.aluno_id "
                    f"WHERE p.presente = 1 AND COALESCE(p.turma_id, a.TurmaID) IN ({ph}) "
                    f"AND {SQL_MATRICULADO_NA_TURMA_DA_PRESENCA}",
                    tuple(allowed_turma_ids),
                )
                ultima = (cur.fetchone() or {}).get("ultima")
                if ultima:
                    from utils.ranking_frequencia import MES_COMPLETO

                    periodo_aviso = (
                        f"Ainda não há presenças em {MES_COMPLETO[mes_sel]} de {ano_sel}. "
                        f"Mostrando {MES_COMPLETO[ultima.month]} de {ultima.year}."
                    )
                    mes_sel, ano_sel = ultima.month, ultima.year

            from utils.ranking_frequencia import ranking_completo_por_turmas as _rcp
            full = ranking_frequencia_por_turmas(
                cur,
                turmas_query,
                mes=mes_sel,
                ano=ano_sel,
                data_inicio=di,
                data_fim=df,
            )
            completo = _rcp(cur, turmas_query, mes=mes_sel, ano=ano_sel, data_inicio=di, data_fim=df)
            turmas_dd = _filtrar_turmas_dd(cur, turmas_info_full)
            slice_, total_pages, total = _paginar_ranking_turmas(full, page, per_page)
            completo_slice, _, _ = _paginar_ranking_turmas(completo, page, per_page)
            return _render(slice_, total_pages, total, turmas_dd, turma_sel_val, completo_slice)
        finally:
            cur.close()
            db.close()

    # --- Professor ---
    if modo == "professor":
        from blueprints.professor.routes import (
            _get_todos_professor_ids,
            _get_turmas_professor,
            _usuario_e_professor_ou_auxiliar,
        )

        if not current_user.has_role("professor") and not _usuario_e_professor_ou_auxiliar():
            flash("Acesso negado.", "danger")
            return redirect(url_for("painel.home"))
        todos = _get_todos_professor_ids()
        if not todos:
            flash("Nenhuma turma vinculada ao professor.", "warning")
            return redirect(url_for("professor.painel_professor"))
        ids_prof = [p[0] for p in todos]
        turmas_info_full = _get_turmas_professor(ids_prof, None)
        allowed_turma_ids = {t["TurmaID"] for t in turmas_info_full}
        back_url = url_for("professor.painel_professor")
        # O ranking é o das turmas do professor; a academia aqui serve só para o
        # shell montar a lateral e o topo.
        academia_id, academias = _get_academias_presenca()
        academias = academias or []
        academia = next((a for a in academias if a.get("id") == academia_id), None)

        turmas_query = list(turmas_info_full)
        turma_sel_val = turma_filtro
        if turma_filtro and turma_filtro in allowed_turma_ids:
            turmas_query = [t for t in turmas_query if t["TurmaID"] == turma_filtro]
        else:
            turma_sel_val = None

        db = get_db_connection()
        cur = db.cursor(dictionary=True)
        try:
            return _render_geral(cur, turmas_query, turmas_info_full, turma_sel_val)
        finally:
            cur.close()
            db.close()

    # --- Academia / gestores ---
    if not (
        current_user.has_role("gestor_academia")
        or current_user.has_role("professor")
        or current_user.has_role("admin")
        or current_user.has_role("gestor_federacao")
        or current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    academia_id, academias = _get_academias_presenca()
    academias = academias or []
    if not academia_id:
        flash("Nenhuma academia disponível para exibir o ranking.", "warning")
        return redirect(url_for("painel.home"))
    academia = next((a for a in academias if a.get("id") == academia_id), None)

    back_url = url_for("presencas.painel_presenca", academia_id=academia_id)

    db = get_db_connection()
    cur = db.cursor(dictionary=True)
    try:
        _sql_t, _pr_t = sql_turmas_da_academia(academia_id)
        cur.execute(_sql_t, _pr_t)
        turmas_info_full = cur.fetchall()
        allowed_turma_ids = {t["TurmaID"] for t in turmas_info_full}

        turmas_query = list(turmas_info_full)
        turma_sel_val = turma_filtro
        if turma_filtro and turma_filtro in allowed_turma_ids:
            turmas_query = [t for t in turmas_query if t["TurmaID"] == turma_filtro]
        else:
            turma_sel_val = None

        return _render_geral(cur, turmas_query, turmas_info_full, turma_sel_val)
    finally:
        cur.close()
        db.close()


@bp_presencas.route("/presencas/ranking-frequencia/detalhe", methods=["GET"])
@login_required
def ranking_frequencia_detalhe():
    """Tabelas com todos os alunos por turma (mesmo período do pódio + total no ano)."""
    from utils.ranking_frequencia import MES_COMPLETO, ranking_completo_por_turmas

    mes_sel, ano_sel, turma_filtro, page, per_page, tipo_filtro = _parse_ranking_frequencia_args()
    di, df = _parse_intervalo_datas_ranking()
    modo = session.get("modo_painel") or ""
    destaque_aluno_id = None
    academia_id = None
    academias = []
    back_url = url_for("painel.home")

    def _render_detalhe(ranking_slice, total_pages, total_turmas, turmas_dd, turma_sel_val):
        pag = {
            "page": page,
            "total_pages": total_pages,
            "total_turmas": total_turmas,
            "per_page": per_page,
            "has_prev": page > 1 and total_pages > 1,
            "has_next": page < total_pages,
            "url_prev": _ranking_frequencia_detalhe_query_url(page=page - 1) if page > 1 else None,
            "url_next": _ranking_frequencia_detalhe_query_url(page=page + 1) if page < total_pages else None,
        }
        ano_min = date.today().year - 8
        ano_max = date.today().year + 1
        anos_opts = list(range(ano_min, ano_max + 1))
        meses_opts = [(i, MES_COMPLETO[i].capitalize()) for i in range(1, 13)]
        url_voltar_podium = _ranking_frequencia_query_url()
        return render_template(
            "presencas/ranking_frequencia_detalhe.html",
            ranking_completo_turmas=ranking_slice,
            destaque_aluno_id=destaque_aluno_id,
            academia_id=academia_id,
            academias=academias or [],
            back_url=back_url,
            mes_sel=mes_sel,
            ano_sel=ano_sel,
            turma_sel=turma_sel_val,
            turmas_opciones=turmas_dd or [],
            pagination=pag,
            ano_min=ano_min,
            ano_max=ano_max,
            anos_opts=anos_opts,
            meses_opts=meses_opts,
            per_page_sel=per_page,
            url_voltar_podium=url_voltar_podium,
            data_inicio_val=(request.args.get("data_inicio") or "").strip()[:10],
            data_fim_val=(request.args.get("data_fim") or "").strip()[:10],
            usa_intervalo_datas=bool(di and df),
        )

    if modo == "aluno":
        if not (current_user.has_role("aluno") or current_user.has_role("admin")):
            flash("Acesso restrito.", "danger")
            return redirect(url_for("painel.home"))
        from blueprints.aluno.painel import _get_aluno

        aluno = _get_aluno()
        if not aluno:
            flash("Aluno não encontrado para este usuário.", "warning")
            return redirect(url_for("painel.home"))
        destaque_aluno_id = aluno.get("id")
        back_url = url_for("painel_aluno.meu_perfil")

        db = get_db_connection()
        cur = db.cursor(dictionary=True)
        try:
            ids = set()
            if aluno.get("TurmaID"):
                ids.add(aluno["TurmaID"])
            cur.execute("SELECT TurmaID FROM aluno_turmas WHERE aluno_id = %s", (aluno["id"],))
            for r in cur.fetchall():
                if r.get("TurmaID"):
                    ids.add(r["TurmaID"])
            if not ids:
                return _render_detalhe([], 1, 0, [], None)
            ph = ",".join(["%s"] * len(ids))
            cur.execute(
                f"SELECT TurmaID, Nome FROM turmas WHERE TurmaID IN ({ph}) ORDER BY Nome",
                tuple(ids),
            )
            turmas_info_full = cur.fetchall()
            allowed_turma_ids = {t["TurmaID"] for t in turmas_info_full}
            turmas_query = list(turmas_info_full)
            turma_sel_val = turma_filtro
            if turma_filtro and turma_filtro in allowed_turma_ids:
                turmas_query = [t for t in turmas_query if t["TurmaID"] == turma_filtro]
            else:
                turma_sel_val = None

            full = ranking_completo_por_turmas(
                cur,
                turmas_query,
                mes=mes_sel,
                ano=ano_sel,
                data_inicio=di,
                data_fim=df,
            )
            slice_, total_pages, total = _paginar_ranking_turmas(full, page, per_page)
            return _render_detalhe(slice_, total_pages, total, turmas_info_full, turma_sel_val)
        finally:
            cur.close()
            db.close()

    if modo == "professor":
        from blueprints.professor.routes import (
            _get_todos_professor_ids,
            _get_turmas_professor,
            _usuario_e_professor_ou_auxiliar,
        )

        if not current_user.has_role("professor") and not _usuario_e_professor_ou_auxiliar():
            flash("Acesso negado.", "danger")
            return redirect(url_for("painel.home"))
        todos = _get_todos_professor_ids()
        if not todos:
            flash("Nenhuma turma vinculada ao professor.", "warning")
            return redirect(url_for("professor.painel_professor"))
        ids_prof = [p[0] for p in todos]
        turmas_info_full = _get_turmas_professor(ids_prof, None)
        allowed_turma_ids = {t["TurmaID"] for t in turmas_info_full}
        back_url = url_for("professor.painel_professor")

        turmas_query = list(turmas_info_full)
        turma_sel_val = turma_filtro
        if turma_filtro and turma_filtro in allowed_turma_ids:
            turmas_query = [t for t in turmas_query if t["TurmaID"] == turma_filtro]
        else:
            turma_sel_val = None

        db = get_db_connection()
        cur = db.cursor(dictionary=True)
        try:
            full = ranking_completo_por_turmas(
                cur,
                turmas_query,
                mes=mes_sel,
                ano=ano_sel,
                data_inicio=di,
                data_fim=df,
            )
            slice_, total_pages, total = _paginar_ranking_turmas(full, page, per_page)
            return _render_detalhe(slice_, total_pages, total, turmas_info_full, turma_sel_val)
        finally:
            cur.close()
            db.close()

    if not (
        current_user.has_role("gestor_academia")
        or current_user.has_role("professor")
        or current_user.has_role("admin")
        or current_user.has_role("gestor_federacao")
        or current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    academia_id, academias = _get_academias_presenca()
    academias = academias or []
    if not academia_id:
        flash("Nenhuma academia disponível para exibir o ranking.", "warning")
        return redirect(url_for("painel.home"))

    back_url = (
        url_for("academia.painel_academia", academia_id=academia_id)
        if academia_id
        else url_for("painel.home")
    )

    db = get_db_connection()
    cur = db.cursor(dictionary=True)
    try:
        _sql_t, _pr_t = sql_turmas_da_academia(academia_id)
        cur.execute(_sql_t, _pr_t)
        turmas_info_full = cur.fetchall()
        allowed_turma_ids = {t["TurmaID"] for t in turmas_info_full}

        turmas_query = list(turmas_info_full)
        turma_sel_val = turma_filtro
        if turma_filtro and turma_filtro in allowed_turma_ids:
            turmas_query = [t for t in turmas_query if t["TurmaID"] == turma_filtro]
        else:
            turma_sel_val = None

        full = ranking_completo_por_turmas(
            cur,
            turmas_query,
            mes=mes_sel,
            ano=ano_sel,
            data_inicio=di,
            data_fim=df,
        )
        slice_, total_pages, total = _paginar_ranking_turmas(full, page, per_page)
        return _render_detalhe(slice_, total_pages, total, turmas_info_full, turma_sel_val)
    finally:
        cur.close()
        db.close()
