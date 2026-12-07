"""Situação do aluno: status, desistência, histórico de aulas, academias
vinculadas e mensagem. Mesmo blueprint de alunos."""
from flask import request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from config import get_db_connection
from utils.alunos_academias import sincronizar_principal
from datetime import date
from dateutil.relativedelta import relativedelta

from .alunos import (  # noqa: F401  (compartilhado com alunos.py)
    _get_academias_ids, bp_alunos,
)


def _corte_cancelamento(form):
    """Data de corte para cancelar mensalidades ao inativar/desistir.

    Sem mês escolhido na tela: hoje (cancela o que vence depois de hoje).
    Com mes_cancelamento/ano_cancelamento: cancela a partir do dia 1 daquele mês.
    """
    hoje = date.today()
    mes = form.get("mes_cancelamento", type=int)
    ano = form.get("ano_cancelamento", type=int)
    if not mes and not ano:
        return hoje
    mes = mes if mes and 1 <= mes <= 12 else hoje.month
    ano = ano if ano and 2000 <= ano <= 2100 else hoje.year
    return date(ano, mes, 1) - relativedelta(days=1)


@bp_alunos.route("/alterar_status_aluno/<int:aluno_id>", methods=["POST"])
@login_required
def alterar_status_aluno(aluno_id):
    destino_ativo = 1 if str(request.form.get("ativo_destino") or "1") == "1" else 0
    next_url = (request.form.get("next") or "").strip()

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute("SELECT id, nome, id_academia, COALESCE(ativo,1) AS ativo FROM alunos WHERE id = %s", (aluno_id,))
        aluno = cursor.fetchone()
        if not aluno:
            flash("Aluno não encontrado.", "danger")
            return redirect(next_url) if (next_url.startswith("/") and "//" not in next_url) else redirect(url_for("alunos.lista_alunos"))

        ids_acessiveis = set(_get_academias_ids() or [])
        pode_gerenciar = current_user.has_role("admin") or (aluno.get("id_academia") in ids_acessiveis)
        if not pode_gerenciar:
            flash("Você não tem permissão para alterar este aluno.", "danger")
            return redirect(next_url) if (next_url.startswith("/") and "//" not in next_url) else redirect(url_for("alunos.lista_alunos"))

        status_txt = "ativo" if destino_ativo == 1 else "inativo"
        cursor.execute(
            "UPDATE alunos SET ativo = %s, status = %s, "
            "data_inativacao = CASE WHEN %s = 0 THEN CURDATE() ELSE NULL END WHERE id = %s",
            (destino_ativo, status_txt, destino_ativo, aluno_id),
        )

        if destino_ativo == 0:
            # Aluno inativo não segue sendo cobrado: cancela sempre as mensalidades
            # em aberto que vencem depois da inativação (o que já venceu é dívida
            # e continua). A tela pode escolher outro mês de corte.
            corte = _corte_cancelamento(request.form)
            from utils.cancelar_mensalidades import cancelar_mensalidades_futuras
            canceladas, reemitir = cancelar_mensalidades_futuras(
                cursor, aluno_id, a_partir=corte,
                usuario_id=getattr(current_user, "id", None),
            )
            msg = f'Aluno "{aluno.get("nome")}" inativado.'
            if canceladas:
                msg += f" {canceladas} mensalidade(s) futura(s) cancelada(s)."
            if reemitir:
                msg += " A cobrança da família foi refeita; reemita o link em Cobrança › Famílias."
            flash(msg, "warning")
        else:
            hoje = date.today()
            turma_id = request.form.get("turma_id", type=int)
            if not turma_id:
                flash("Selecione a turma para reativar o aluno.", "danger")
                return redirect(next_url) if (next_url.startswith("/") and "//" not in next_url) else redirect(url_for("alunos.lista_alunos"))

            if not aluno.get("id_academia"):
                flash("Aluno sem academia vinculada; não é possível definir turma.", "danger")
                return redirect(next_url) if (next_url.startswith("/") and "//" not in next_url) else redirect(url_for("alunos.lista_alunos"))

            cursor.execute(
                "SELECT TurmaID FROM turmas WHERE TurmaID = %s AND id_academia = %s",
                (turma_id, aluno.get("id_academia")),
            )
            if not cursor.fetchone():
                flash("Turma inválida para a academia deste aluno.", "danger")
                return redirect(next_url) if (next_url.startswith("/") and "//" not in next_url) else redirect(url_for("alunos.lista_alunos"))

            gerar_mens = str(request.form.get("gerar_mensalidade") or "").strip() in ("1", "on", "true")
            plano_id = None
            valor_plano = 0.0
            mes_ini = hoje.month
            ano_ref = hoje.year
            dia_venc = 10
            if gerar_mens:
                plano_id = request.form.get("mensalidade_id", type=int)
                if not plano_id:
                    flash("Selecione o plano para gerar a mensalidade ou desmarque a opção.", "danger")
                    return redirect(next_url) if (next_url.startswith("/") and "//" not in next_url) else redirect(url_for("alunos.lista_alunos"))
                cursor.execute(
                    "SELECT id, nome, valor FROM mensalidades WHERE id = %s AND id_academia = %s",
                    (plano_id, aluno.get("id_academia")),
                )
                plano_row = cursor.fetchone()
                if not plano_row:
                    flash("Plano de mensalidade não encontrado para esta academia.", "danger")
                    return redirect(next_url) if (next_url.startswith("/") and "//" not in next_url) else redirect(url_for("alunos.lista_alunos"))
                valor_plano = float(plano_row.get("valor", 0) or 0)
                ano_ref = request.form.get("ano_ref", type=int) or hoje.year
                mes_ini = request.form.get("mes_inicial", type=int) or hoje.month
                if mes_ini < 1 or mes_ini > 12:
                    mes_ini = hoje.month
                if ano_ref < 2000 or ano_ref > 2100:
                    ano_ref = hoje.year
                dia_venc = min(31, max(1, request.form.get("dia_vencimento", type=int) or 10))

            cursor.execute(
                "UPDATE alunos SET ativo = %s, status = %s, TurmaID = %s WHERE id = %s",
                (destino_ativo, status_txt, turma_id, aluno_id),
            )
            try:
                cursor.execute(
                    "INSERT IGNORE INTO aluno_turmas (aluno_id, TurmaID) VALUES (%s, %s)",
                    (aluno_id, turma_id),
                )
            except Exception:
                pass

            msg_extra = []
            if gerar_mens and plano_id:
                dias_por_mes = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 31, 12: 31}
                dia = min(dia_venc, dias_por_mes.get(mes_ini, 28))
                data_venc = date(ano_ref, mes_ini, dia)
                data_venc_s = data_venc.strftime("%Y-%m-%d")
                cursor.execute(
                    """SELECT 1 FROM mensalidade_aluno
                       WHERE aluno_id = %s AND mensalidade_id = %s
                       AND data_vencimento = %s AND status != 'cancelado'""",
                    (aluno_id, plano_id, data_venc_s),
                )
                if cursor.fetchone():
                    msg_extra.append(
                        f"Já existia mensalidade em {mes_ini:02d}/{ano_ref}; nenhuma nova cobrança criada."
                    )
                else:
                    cursor.execute(
                        """INSERT INTO mensalidade_aluno (mensalidade_id, aluno_id, turma_id, data_vencimento, valor, status)
                           VALUES (%s, %s, %s, %s, %s, 'pendente')""",
                        (plano_id, aluno_id, turma_id, data_venc_s, valor_plano),
                    )
                    msg_extra.append(f"Mensalidade gerada ({mes_ini:02d}/{ano_ref}).")

            flash(
                f'Aluno "{aluno.get("nome")}" reativado com turma definida.'
                + (" " + " ".join(msg_extra) if msg_extra else ""),
                "success",
            )

        db.commit()
    except Exception as e:
        db.rollback()
        flash(f"Erro ao alterar status do aluno: {e}", "danger")
    finally:
        db.close()

    if next_url.startswith("/") and "//" not in next_url:
        return redirect(next_url)
    return redirect(url_for("alunos.lista_alunos"))


@bp_alunos.route("/historico_aulas/<int:aluno_id>", methods=["GET"])
@login_required
def historico_aulas(aluno_id):
    mes = request.args.get("mes", type=int) or date.today().month
    ano = request.args.get("ano", type=int) or date.today().year
    periodo = (request.args.get("periodo") or "mes").strip().lower()
    if periodo not in ("mes", "ano"):
        periodo = "mes"
    if not (1 <= mes <= 12):
        mes = date.today().month
    if ano < 2000 or ano > 2100:
        ano = date.today().year

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute("SELECT id, id_academia FROM alunos WHERE id = %s", (aluno_id,))
        aluno = cursor.fetchone()
        if not aluno:
            return jsonify({"erro": "Aluno não encontrado"}), 404
        ids_acessiveis = set(_get_academias_ids() or [])
        if not current_user.has_role("admin") and aluno.get("id_academia") not in ids_acessiveis:
            return jsonify({"erro": "Sem permissão"}), 403

        base_sql = """
            SELECT p.data_presenca, p.presente, p.horario_aula,
                   COALESCE(t.Nome, '') AS turma_nome,
                   ra.observacao AS obs_aula,
                   po.observacao AS obs_aluno
            FROM presencas p
            LEFT JOIN turmas t ON t.TurmaID = p.turma_id
            LEFT JOIN registros_aula_presenca ra
                   ON ra.turma_id = p.turma_id
                  AND ra.data_aula = p.data_presenca
                  AND ra.horario_aula = p.horario_aula
            LEFT JOIN presencas_observacao_aluno po
                   ON po.aluno_id = p.aluno_id
                  AND po.turma_id = p.turma_id
                  AND po.data_aula = p.data_presenca
                  AND po.horario_aula = p.horario_aula
        """
        if periodo == "ano":
            cursor.execute(base_sql + """
                WHERE p.aluno_id = %s AND YEAR(p.data_presenca) = %s
                ORDER BY p.data_presenca, p.horario_aula
            """, (aluno_id, ano))
        else:
            cursor.execute(base_sql + """
                WHERE p.aluno_id = %s AND YEAR(p.data_presenca) = %s AND MONTH(p.data_presenca) = %s
                ORDER BY p.data_presenca, p.horario_aula
            """, (aluno_id, ano, mes))
        rows = cursor.fetchall()

        dias = []
        for r in rows:
            horario = ""
            if r["horario_aula"]:
                try:
                    h = r["horario_aula"]
                    if hasattr(h, "seconds"):
                        total_s = h.seconds
                        horario = f"{total_s//3600:02d}:{(total_s%3600)//60:02d}"
                    else:
                        horario = str(h)[:5]
                except Exception:
                    horario = str(r["horario_aula"])[:5]
            dias.append({
                "data": str(r["data_presenca"]),
                "presente": bool(r["presente"]),
                "horario": horario,
                "turma_nome": r["turma_nome"],
                "obs_aula": r["obs_aula"] or "",
                "obs_aluno": r["obs_aluno"] or "",
            })

        total = len(dias)
        presentes = sum(1 for d in dias if d["presente"])
        faltas = total - presentes
        pct = round(presentes / total * 100, 1) if total > 0 else None

        return jsonify({
            "periodo": periodo,
            "mes": mes if periodo == "mes" else None,
            "ano": ano,
            "dias": dias,
            "total": total,
            "presentes": presentes,
            "faltas": faltas,
            "percentual": pct,
        })
    finally:
        cursor.close()
        db.close()


@bp_alunos.route("/desistencia_dados/<int:aluno_id>", methods=["GET"])
@login_required
def desistencia_dados(aluno_id):
    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, nome, id_academia, COALESCE(ativo,1) AS ativo, TurmaID FROM alunos WHERE id = %s",
            (aluno_id,),
        )
        aluno = cursor.fetchone()
        if not aluno:
            return jsonify({"erro": "Aluno não encontrado"}), 404

        ids_acessiveis = set(_get_academias_ids() or [])
        if not current_user.has_role("admin") and aluno.get("id_academia") not in ids_acessiveis:
            return jsonify({"erro": "Sem permissão"}), 403

        # Turmas do aluno via aluno_turmas (N:N)
        cursor.execute("""
            SELECT t.TurmaID AS turma_id, t.Nome AS turma_nome
            FROM aluno_turmas at2
            JOIN turmas t ON t.TurmaID = at2.TurmaID
            WHERE at2.aluno_id = %s
            ORDER BY t.Nome
        """, (aluno_id,))
        turmas = list(cursor.fetchall())

        # Matrícula legada em alunos.TurmaID: incluir se ainda não está em aluno_turmas
        legacy_tid = aluno.get("TurmaID")
        ids_nn = {t["turma_id"] for t in turmas}
        if legacy_tid and legacy_tid not in ids_nn:
            cursor.execute(
                """
                SELECT t.TurmaID AS turma_id, t.Nome AS turma_nome
                FROM turmas t
                WHERE t.TurmaID = %s
                """,
                (legacy_tid,),
            )
            row_legacy = cursor.fetchone()
            if row_legacy:
                turmas.append(row_legacy)
                turmas.sort(key=lambda x: (x.get("turma_nome") or ""))

        # Se não houver N:N nem TurmaID preenchido, lista vazia (comportamento anterior quando só legacy existia)
        if not turmas and aluno.get("id_academia"):
            cursor.execute("""
                SELECT t.TurmaID AS turma_id, t.Nome AS turma_nome
                FROM alunos a
                JOIN turmas t ON t.TurmaID = a.TurmaID
                WHERE a.id = %s AND a.TurmaID IS NOT NULL
            """, (aluno_id,))
            turmas = cursor.fetchall()

        hoje = date.today()

        return jsonify({
            "turmas": [{"turma_id": t["turma_id"], "turma_nome": t["turma_nome"]} for t in turmas],
            "hoje_mes": hoje.month,
            "hoje_ano": hoje.year,
        })
    finally:
        cursor.close()
        db.close()


@bp_alunos.route("/registrar_desistencia/<int:aluno_id>", methods=["POST"])
@login_required
def registrar_desistencia(aluno_id):
    next_url = (request.form.get("next") or "").strip()

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, nome, id_academia, COALESCE(ativo,1) AS ativo, TurmaID FROM alunos WHERE id = %s",
            (aluno_id,),
        )
        aluno = cursor.fetchone()
        if not aluno:
            flash("Aluno não encontrado.", "danger")
            return redirect(next_url if (next_url.startswith("/") and "//" not in next_url) else url_for("alunos.lista_alunos"))

        ids_acessiveis = set(_get_academias_ids() or [])
        if not current_user.has_role("admin") and aluno.get("id_academia") not in ids_acessiveis:
            flash("Sem permissão.", "danger")
            return redirect(next_url if (next_url.startswith("/") and "//" not in next_url) else url_for("alunos.lista_alunos"))

        legacy_tid = aluno.get("TurmaID")

        # Turmas a remover (linhas em aluno_turmas + eventual matrícula só em alunos.TurmaID)
        turmas_desativar = request.form.getlist("turmas_desativar")
        removidas = 0
        ids_remover = []
        for tid in turmas_desativar:
            try:
                tid_int = int(tid)
            except (ValueError, TypeError):
                continue
            ids_remover.append(tid_int)
            cursor.execute("DELETE FROM aluno_turmas WHERE aluno_id = %s AND TurmaID = %s", (aluno_id, tid_int))
            removidas += cursor.rowcount

        # Se a turma legada (campo TurmaID) foi desistida, atualizar para outra turma restante em N:N ou NULL
        if legacy_tid and ids_remover and legacy_tid in ids_remover:
            cursor.execute(
                "SELECT TurmaID FROM aluno_turmas WHERE aluno_id = %s ORDER BY TurmaID LIMIT 1",
                (aluno_id,),
            )
            subst = cursor.fetchone()
            novo_tid = subst["TurmaID"] if subst else None
            cursor.execute("UPDATE alunos SET TurmaID = %s WHERE id = %s", (novo_tid, aluno_id))

        # Cancelar mensalidades selecionadas
        mens_cancelar = request.form.getlist("mensalidades_cancelar")
        canceladas_ids = 0
        if mens_cancelar:
            ids_validos = []
            for mid in mens_cancelar:
                try:
                    ids_validos.append(int(mid))
                except (ValueError, TypeError):
                    pass
            if ids_validos:
                placeholders = ",".join(["%s"] * len(ids_validos))
                cursor.execute(
                    f"UPDATE mensalidade_aluno SET status='cancelado' WHERE id IN ({placeholders}) AND aluno_id=%s "
                    "AND status IN ('pendente', 'atrasado')",
                    ids_validos + [aluno_id],
                )
                canceladas_ids = cursor.rowcount

        # Cancelar mensalidades a partir de mês/ano
        from utils.cancelar_mensalidades import cancelar_mensalidades_futuras
        canceladas_periodo = 0
        reemitir = 0
        cancelar_periodo = str(request.form.get("cancelar_mensalidades_periodo") or "").strip() in ("1", "on", "true")
        if cancelar_periodo:
            canceladas_periodo, reemitir = cancelar_mensalidades_futuras(
                cursor, aluno_id, a_partir=_corte_cancelamento(request.form),
                academias=[aluno.get("id_academia")], motivo="Desistência",
                usuario_id=getattr(current_user, "id", None),
            )

        # Inativar só se não restar matrícula nem em aluno_turmas nem em TurmaID (legado)
        cursor.execute("SELECT COUNT(*) AS total FROM aluno_turmas WHERE aluno_id = %s", (aluno_id,))
        restantes_nn = (cursor.fetchone() or {}).get("total", 0)
        cursor.execute("SELECT TurmaID FROM alunos WHERE id = %s", (aluno_id,))
        turma_id_depois = (cursor.fetchone() or {}).get("TurmaID")
        inativar = restantes_nn == 0 and turma_id_depois is None
        if inativar:
            cursor.execute("UPDATE alunos SET ativo=0, status='inativo', data_inativacao=CURDATE() WHERE id=%s", (aluno_id,))
            # Saiu de todas as turmas: nada do que vence daqui pra frente fica em aberto.
            n, r = cancelar_mensalidades_futuras(
                cursor, aluno_id, motivo="Aluno inativado (desistência)",
                usuario_id=getattr(current_user, "id", None),
            )
            canceladas_periodo += n
            reemitir += r

        db.commit()

        partes = []
        if removidas:
            partes.append(f"{removidas} matrícula(s) removida(s)")
        canceladas_total = canceladas_ids + canceladas_periodo
        if canceladas_total:
            partes.append(f"{canceladas_total} mensalidade(s) cancelada(s)")
        if inativar:
            partes.append("aluno inativado automaticamente")
        if reemitir:
            partes.append("cobrança da família refeita (reemita o link em Cobrança › Famílias)")

        msg = f'Desistência de "{aluno.get("nome")}" registrada'
        if partes:
            msg += ": " + ", ".join(partes) + "."
        flash(msg, "warning")
    except Exception as e:
        db.rollback()
        flash(f"Erro ao registrar desistência: {e}", "danger")
    finally:
        cursor.close()
        db.close()

    if next_url.startswith("/") and "//" not in next_url:
        return redirect(next_url)
    return redirect(url_for("alunos.lista_alunos"))


def _pode_gerir_vinculos(cur, aluno_id, academia_alvo=None):
    """Quem mexe nos vínculos de academia do aluno: admin, ou quem administra a
    academia PRINCIPAL dele. Para remover um vínculo, vale também quem administra
    a academia que está sendo removida. Antes bastava o nome do papel: o gestor
    de uma academia vinculava o aluno de outra à sua e passava a ver e editar a
    ficha — e ainda podia torná-la a principal."""
    if current_user.has_role("admin"):
        return True
    ids = set(_get_academias_ids() or [])
    cur.execute("SELECT id_academia FROM alunos WHERE id = %s", (aluno_id,))
    linha = cur.fetchone()
    principal = (linha or {}).get("id_academia") if isinstance(linha, dict) else (linha or [None])[0]
    if principal in ids:
        return True
    return academia_alvo is not None and academia_alvo in ids


@bp_alunos.route("/<int:aluno_id>/academias", methods=["GET"])
@login_required
def academias_do_aluno_view(aluno_id):
    """Academias vinculadas e as que ainda podem ser vinculadas."""
    from utils.alunos_academias import academias_do_aluno, academias_disponiveis_para_vinculo
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True, buffered=True)
    try:
        cur.execute("SELECT id, nome, id_academia FROM alunos WHERE id = %s", (aluno_id,))
        aluno = cur.fetchone()
        if not aluno or not _pode_gerir_vinculos(cur, aluno_id):
            return jsonify({"erro": "Aluno não encontrado."}), 404
        return jsonify({
            "aluno": aluno["nome"],
            "vinculadas": academias_do_aluno(cur, aluno_id),
            "disponiveis": academias_disponiveis_para_vinculo(cur, aluno_id),
        })
    finally:
        cur.close()
        conn.close()


@bp_alunos.route("/<int:aluno_id>/academias/vincular", methods=["POST"])
@login_required
def vincular_academia(aluno_id):
    """Vincula o aluno a outra academia da mesma associação."""
    if not (current_user.has_role("admin") or current_user.has_role("gestor_associacao")
            or current_user.has_role("gestor_academia")):
        flash("Você não tem permissão para vincular academias.", "danger")
        return redirect(url_for("alunos.editar_aluno", aluno_id=aluno_id))

    from utils.alunos_academias import vincular
    academia_id = request.form.get("academia_id", type=int)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True, buffered=True)
    try:
        if not _pode_gerir_vinculos(cur, aluno_id, None):
            flash("Você não administra a academia deste aluno.", "danger")
            return redirect(url_for("alunos.lista_alunos"))
        ok, mensagem = vincular(cur, aluno_id, academia_id, usuario_id=current_user.id)
        conn.commit()
        flash(mensagem, "success" if ok else "warning")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("alunos.editar_aluno", aluno_id=aluno_id))


@bp_alunos.route("/<int:aluno_id>/academias/desvincular", methods=["POST"])
@login_required
def desvincular_academia(aluno_id):
    """Remove um vínculo adicional (a principal não pode ser removida aqui)."""
    if not (current_user.has_role("admin") or current_user.has_role("gestor_associacao")
            or current_user.has_role("gestor_academia")):
        flash("Você não tem permissão para remover vínculos.", "danger")
        return redirect(url_for("alunos.editar_aluno", aluno_id=aluno_id))

    from utils.alunos_academias import desvincular
    academia_id = request.form.get("academia_id", type=int)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True, buffered=True)
    try:
        if not _pode_gerir_vinculos(cur, aluno_id, academia_id):
            flash("Você não administra a academia deste aluno.", "danger")
            return redirect(url_for("alunos.lista_alunos"))
        ok, mensagem = desvincular(cur, aluno_id, academia_id)
        conn.commit()
        flash(mensagem, "success" if ok else "warning")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("alunos.editar_aluno", aluno_id=aluno_id))


@bp_alunos.route("/<int:aluno_id>/academias/tornar-principal", methods=["POST"])
@login_required
def tornar_principal_academia(aluno_id):
    """
    Troca a academia PRINCIPAL do aluno por uma das vinculadas.

    A academia principal é a que conta nos relatórios e é o `alunos.id_academia`.
    Só pode virar principal uma academia à qual o aluno já esteja vinculado.
    """
    if not (current_user.has_role("admin") or current_user.has_role("gestor_associacao")
            or current_user.has_role("gestor_academia")):
        flash("Você não tem permissão para trocar a academia principal.", "danger")
        return redirect(url_for("alunos.editar_aluno", aluno_id=aluno_id))

    from utils.alunos_academias import sincronizar_principal
    academia_id = request.form.get("academia_id", type=int)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True, buffered=True)
    try:
        if not _pode_gerir_vinculos(cur, aluno_id):
            flash("Você não administra a academia deste aluno.", "danger")
            return redirect(url_for("alunos.lista_alunos"))
        # A academia precisa estar entre os vínculos do aluno (mesma associação).
        cur.execute(
            "SELECT 1 FROM alunos_academias WHERE aluno_id = %s AND academia_id = %s",
            (aluno_id, academia_id))
        if not cur.fetchone():
            flash("Vincule o aluno a essa academia antes de torná-la principal.", "warning")
            return redirect(url_for("alunos.editar_aluno", aluno_id=aluno_id))

        # A associação/federação da nova principal passam a valer para o aluno.
        cur.execute(
            """SELECT ac.id_associacao, ass.id_federacao
               FROM academias ac
               LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
               WHERE ac.id = %s""", (academia_id,))
        dest = cur.fetchone() or {}
        cur.execute(
            "UPDATE alunos SET id_academia = %s, id_associacao = %s, id_federacao = %s WHERE id = %s",
            (academia_id, dest.get("id_associacao"), dest.get("id_federacao"), aluno_id))
        sincronizar_principal(cur, aluno_id, academia_id)
        conn.commit()

        cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
        nome = (cur.fetchone() or {}).get("nome") or "a academia selecionada"
        flash(f"{nome} agora é a academia principal do aluno.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("alunos.editar_aluno", aluno_id=aluno_id))


# ======================================================
# 🔹 Mensagens da ficha do aluno (ocorrência, faltas, texto livre, modelos)
# ======================================================
def _pode_falar_com_aluno(aluno_id):
    """(aluno, erro). Confere que o aluno é de uma academia do usuário.

    O id chega pela URL e é editável; sem esta checagem, qualquer gestor
    mandaria mensagem para o aluno de outra academia.
    """
    from utils import whatsapp_aluno as wa

    if not (current_user.has_role("admin")
            or current_user.has_role("gestor_academia")
            or current_user.has_role("gestor_associacao")
            or current_user.has_role("gestor_federacao")
            or current_user.has_role("professor")):
        return None, "Acesso negado."
    aluno = wa.dados_do_aluno(aluno_id)
    if not aluno:
        return None, "Aluno não encontrado."
    if current_user.has_role("admin"):
        return aluno, ""
    from utils.escopo import academias_do_usuario
    if aluno.get("id_academia") not in academias_do_usuario():
        return None, "Este aluno não é de uma academia sua."
    return aluno, ""


def _extra_da_mensagem(aluno_id):
    """Placeholders que dependem do formulário: ocorrência e faltas."""
    from utils import whatsapp_aluno as wa

    faltas, periodo = wa.contar_faltas(
        aluno_id,
        mes=request.values.get("mes", type=int),
        ano=request.values.get("ano", type=int))
    return {
        "ocorrencia": (request.values.get("ocorrencia") or "").strip(),
        "faltas": faltas,
        "periodo": periodo,
    }


@bp_alunos.route("/<int:aluno_id>/mensagem/previa", methods=["POST"])
@login_required
def mensagem_previa(aluno_id):
    """O texto como sairá. A tela mostra antes de qualquer envio."""
    from utils import whatsapp_aluno as wa

    aluno, erro = _pode_falar_com_aluno(aluno_id)
    if erro:
        return jsonify({"ok": False, "erro": erro}), 403
    texto, erro = wa.previa(
        aluno_id, (request.form.get("tipo") or "livre").strip(),
        academia_id=aluno.get("id_academia"),
        texto_livre=request.form.get("texto"),
        extra=_extra_da_mensagem(aluno_id))
    return jsonify({"ok": not erro, "texto": texto, "erro": erro,
                    "destinatario": wa.destinatario(aluno)[1]})


@bp_alunos.route("/<int:aluno_id>/mensagem", methods=["POST"])
@login_required
def mensagem_enviar(aluno_id):
    """Envia a mensagem para o contato do aluno e registra no histórico."""
    from utils import whatsapp_aluno as wa

    aluno, erro = _pode_falar_com_aluno(aluno_id)
    if erro:
        return jsonify({"ok": False, "erro": erro}), 403
    ok, msg = wa.enviar(
        aluno_id, (request.form.get("tipo") or "livre").strip(),
        academia_id=aluno.get("id_academia"),
        texto_livre=request.form.get("texto"),
        extra=_extra_da_mensagem(aluno_id),
        usuario_id=current_user.id)
    return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)
