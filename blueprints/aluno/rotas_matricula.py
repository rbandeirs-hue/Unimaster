"""Matrícula: turmas do aluno, matrícula inicial e transferência entre academias.
Mesmo blueprint de alunos."""
from flask import render_template, request, redirect, url_for, flash, current_app, session, jsonify
from flask_login import login_required, current_user
from config import get_db_connection
from utils.planos_modalidade import filtrar_contexto as filtrar_planos
from utils.alunos_academias import sincronizar_principal
from datetime import datetime, date
from utils import graduacao_modalidade as grad_mod

from .alunos import (  # noqa: F401  (compartilhado com alunos.py)
    MESES_MATRICULA, _DIAS_POR_MES, _carregar_modalidades_form,
    _pode_gerenciar_aluno_academia, _pode_transferir_aluno_academia_modo_associacao,
    bp_alunos,
)


def _idade_anos_completa(data_nascimento):
    """Idade em anos completos (mesma regra da matrícula em turmas)."""
    if not data_nascimento:
        return None
    if isinstance(data_nascimento, str):
        try:
            data_nascimento = datetime.strptime(str(data_nascimento)[:10], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None
    if isinstance(data_nascimento, datetime):
        data_nascimento = data_nascimento.date()
    if not isinstance(data_nascimento, date):
        return None
    hoje = date.today()
    idade = hoje.year - data_nascimento.year
    if (hoje.month, hoje.day) < (data_nascimento.month, data_nascimento.day):
        idade -= 1
    return idade if idade >= 0 else None


def _permite_modal_matricula_turma():
    """Lista de alunos: modal de matrícula só no modo academia (gestor/professor) ou admin."""
    if current_user.has_role("admin"):
        return True
    return session.get("modo_painel") == "academia" and (
        current_user.has_role("gestor_academia") or current_user.has_role("professor")
    )


@bp_alunos.route("/turmas-matricula/<int:aluno_id>", methods=["GET"])
@login_required
def turmas_matricula_json(aluno_id):
    """JSON: turmas matriculadas, disponíveis na academia e planos (modal matrícula — modo academia)."""
    if not _permite_modal_matricula_turma():
        return (
            jsonify({"ok": False, "msg": "Disponível apenas no modo academia."}),
            403,
        )
    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, nome, id_academia, data_nascimento, TurmaID
            FROM alunos WHERE id = %s
            """,
            (aluno_id,),
        )
        aluno = cursor.fetchone()
        if not aluno:
            return jsonify({"ok": False, "msg": "Aluno não encontrado"}), 404
        if not _pode_gerenciar_aluno_academia(aluno.get("id_academia")):
            return jsonify({"ok": False, "msg": "Sem permissão"}), 403
        id_acad = aluno.get("id_academia")

        matriculadas = []
        try:
            cursor.execute(
                """
                SELECT t.TurmaID AS turma_id, t.Nome AS nome
                FROM aluno_turmas at
                JOIN turmas t ON t.TurmaID = at.TurmaID
                WHERE at.aluno_id = %s
                ORDER BY t.Nome
                """,
                (aluno_id,),
            )
            matriculadas = cursor.fetchall() or []
        except Exception:
            matriculadas = []

        mat_ids = {m["turma_id"] for m in matriculadas}
        tid_leg = aluno.get("TurmaID")
        if tid_leg and tid_leg not in mat_ids:
            try:
                cursor.execute(
                    """
                    SELECT TurmaID AS turma_id, Nome AS nome FROM turmas
                    WHERE TurmaID = %s AND id_academia = %s
                    """,
                    (tid_leg, id_acad),
                )
                row_leg = cursor.fetchone()
                if row_leg:
                    matriculadas.append(row_leg)
                    mat_ids.add(tid_leg)
            except Exception:
                pass

        idade_aluno = _idade_anos_completa(aluno.get("data_nascimento"))
        todas = []
        try:
            cursor.execute(
                """
                SELECT TurmaID AS turma_id, Nome AS nome,
                       IdadeMin AS idade_min, IdadeMax AS idade_max
                FROM turmas WHERE id_academia = %s ORDER BY Nome
                """,
                (id_acad,),
            )
            todas = cursor.fetchall() or []
        except Exception:
            try:
                cursor.execute(
                    """
                    SELECT TurmaID AS turma_id, Nome AS nome
                    FROM turmas WHERE id_academia = %s ORDER BY Nome
                    """,
                    (id_acad,),
                )
                todas = cursor.fetchall() or []
                for row in todas:
                    row.setdefault("idade_min", None)
                    row.setdefault("idade_max", None)
            except Exception:
                todas = []

        disponiveis = []
        for t in todas:
            tid = t["turma_id"]
            if tid in mat_ids:
                continue
            imin, imax = t.get("idade_min"), t.get("idade_max")
            idade_ok = True
            if imin is not None or imax is not None:
                if idade_aluno is None:
                    idade_ok = False
                else:
                    lo = int(imin) if imin is not None else 0
                    hi = int(imax) if imax is not None else 999
                    idade_ok = lo <= idade_aluno <= hi
            disponiveis.append(
                {
                    "turma_id": int(tid) if tid is not None else None,
                    "nome": t["nome"],
                    "idade_min": imin,
                    "idade_max": imax,
                    "idade_ok": idade_ok,
                }
            )

        planos = []
        try:
            cursor.execute(
                """
                SELECT id, nome, valor FROM mensalidades
                WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome
                """,
                (id_acad,),
            )
            rows_pl = filtrar_planos(cursor, cursor.fetchall() or [], id_acad)
        except Exception:
            try:
                cursor.execute(
                    """
                    SELECT id, nome, valor FROM mensalidades
                    WHERE id_academia = %s ORDER BY nome
                    """,
                    (id_acad,),
                )
                rows_pl = cursor.fetchall() or []
            except Exception:
                rows_pl = []
        for p in rows_pl:
            try:
                val = float(p.get("valor") or 0)
            except (TypeError, ValueError):
                val = 0.0
            planos.append(
                {
                    "id": p["id"],
                    "nome": p["nome"],
                    "valor": val,
                }
            )

        hoje = date.today()
        return jsonify(
            {
                "ok": True,
                "aluno": {"id": aluno["id"], "nome": aluno["nome"]},
                "matriculadas": [
                    {"turma_id": m["turma_id"], "nome": m["nome"]} for m in matriculadas
                ],
                "disponiveis": disponiveis,
                "planos": planos,
                "idade_aluno": idade_aluno,
                "hoje": {"mes": hoje.month, "ano": hoje.year},
            }
        )
    except Exception as e:
        try:
            current_app.logger.exception("turmas_matricula_json aluno_id=%s", aluno_id)
        except Exception:
            pass
        return (
            jsonify(
                {
                    "ok": False,
                    "msg": "Erro ao carregar dados da matrícula. Verifique se as tabelas turmas, aluno_turmas e mensalidades estão atualizadas.",
                }
            ),
            500,
        )
    finally:
        try:
            cursor.close()
            db.close()
        except Exception:
            pass


@bp_alunos.route(
    "/transferir-academia-associacao/<int:aluno_id>",
    methods=["POST"],
)
@login_required
def transferir_aluno_academia_associacao(aluno_id):
    """Modo associação: move aluno para outra academia da mesma associação; remove turmas e cancela mensalidades futuras na origem."""
    if not _pode_transferir_aluno_academia_modo_associacao():
        flash("Transferência disponível apenas no modo associação.", "danger")
        return redirect(url_for("alunos.lista_alunos"))

    destino_id = request.form.get("id_academia_destino", type=int)
    next_url = (request.form.get("next") or "").strip()
    if not destino_id:
        flash("Selecione a academia de destino.", "danger")
        return (
            redirect(next_url)
            if (next_url.startswith("/") and "//" not in next_url)
            else redirect(url_for("alunos.lista_alunos"))
        )

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT a.id, a.nome, a.id_academia, a.id_associacao, a.TurmaID
            FROM alunos a
            WHERE a.id = %s
            """,
            (aluno_id,),
        )
        aluno = cursor.fetchone()
        if not aluno:
            flash("Aluno não encontrado.", "danger")
            return redirect(url_for("alunos.lista_alunos"))

        origem_id = aluno.get("id_academia")
        if not origem_id:
            flash("Aluno sem academia de origem.", "danger")
            return redirect(url_for("alunos.lista_alunos"))

        if int(destino_id) == int(origem_id):
            flash("Selecione uma academia diferente da atual.", "warning")
            return (
                redirect(next_url)
                if (next_url.startswith("/") and "//" not in next_url)
                else redirect(url_for("alunos.lista_alunos"))
            )

        cursor.execute(
            "SELECT id, id_associacao FROM academias WHERE id IN (%s, %s)",
            (origem_id, destino_id),
        )
        rows_ac = cursor.fetchall()
        by_id = {int(r["id"]): r for r in rows_ac}
        if int(origem_id) not in by_id or int(destino_id) not in by_id:
            flash("Academia de origem ou destino inválida.", "danger")
            return redirect(url_for("alunos.lista_alunos"))

        assoc_orig = by_id[int(origem_id)].get("id_associacao")
        assoc_dest = by_id[int(destino_id)].get("id_associacao")
        if assoc_orig is None or assoc_dest is None or int(assoc_orig) != int(assoc_dest):
            flash("As duas academias precisam pertencer à mesma associação.", "danger")
            return redirect(url_for("alunos.lista_alunos"))

        if current_user.has_role("gestor_associacao"):
            uid_assoc = getattr(current_user, "id_associacao", None)
            if uid_assoc is None or int(uid_assoc) != int(assoc_orig):
                flash("Sem permissão para transferir este aluno.", "danger")
                return redirect(url_for("alunos.lista_alunos"))

        cursor.execute(
            """
            SELECT ac.id AS id_academia, ac.id_associacao, ass.id_federacao
            FROM academias ac
            LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
            WHERE ac.id = %s
            """,
            (destino_id,),
        )
        dest_meta = cursor.fetchone()
        if not dest_meta:
            flash("Academia de destino não encontrada.", "danger")
            return redirect(url_for("alunos.lista_alunos"))

        id_assoc_new = dest_meta.get("id_associacao")
        id_fed_new = dest_meta.get("id_federacao")

        cursor.execute("DELETE FROM aluno_turmas WHERE aluno_id = %s", (aluno_id,))

        cursor.execute(
            """
            UPDATE mensalidade_aluno ma
            INNER JOIN mensalidades m ON m.id = ma.mensalidade_id
            SET ma.status = 'cancelado'
            WHERE ma.aluno_id = %s
              AND m.id_academia = %s
              AND ma.status NOT IN ('cancelado', 'pago')
              AND ma.data_vencimento >= CURDATE()
            """,
            (aluno_id, origem_id),
        )
        n_cancel = cursor.rowcount or 0

        cursor.execute(
            """
            UPDATE alunos
            SET id_academia = %s,
                id_associacao = %s,
                id_federacao = %s,
                TurmaID = NULL
            WHERE id = %s
            """,
            (
                destino_id,
                id_assoc_new,
                id_fed_new,
                aluno_id,
            ),
        )

        # A academia principal mudou: reflete em alunos_academias para os vínculos
        # não apontarem para a academia antiga como principal.
        sincronizar_principal(cursor, aluno_id, destino_id)

        db.commit()
        flash(
            f'Aluno "{aluno.get("nome")}" transferido. Turmas da academia anterior foram removidas. '
            f"{n_cancel} cobrança(s) de mensalidade com vencimento futuro na academia de origem foram canceladas. "
            "Na nova academia, conclua matrícula em turma e mensalidade.",
            "success",
        )
    except Exception as e:
        db.rollback()
        flash(f"Erro ao transferir aluno: {e}", "danger")
    finally:
        cursor.close()
        db.close()

    if next_url.startswith("/") and "//" not in next_url:
        return redirect(next_url)
    return redirect(url_for("alunos.lista_alunos"))


@bp_alunos.route("/matricular-turma/<int:aluno_id>", methods=["POST"])
@login_required
def matricular_turma_post(aluno_id):
    """Matricula o aluno em uma turma da própria academia; opcionalmente gera mensalidade."""
    if not _permite_modal_matricula_turma():
        return (
            jsonify({"ok": False, "msg": "Disponível apenas no modo academia."}),
            403,
        )
    data = request.get_json(silent=True) or {}
    try:
        turma_id = int(data.get("turma_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "Selecione uma turma."}), 400
    excecao = bool(data.get("excecao_idade"))
    gerar_mens = bool(data.get("gerar_mensalidade"))

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, nome, id_academia, data_nascimento, TurmaID FROM alunos WHERE id = %s",
            (aluno_id,),
        )
        aluno = cursor.fetchone()
        if not aluno:
            return jsonify({"ok": False, "msg": "Aluno não encontrado"}), 404
        if not _pode_gerenciar_aluno_academia(aluno.get("id_academia")):
            return jsonify({"ok": False, "msg": "Sem permissão"}), 403

        cursor.execute(
            "SELECT id_academia, IdadeMin, IdadeMax, Nome FROM turmas WHERE TurmaID = %s",
            (turma_id,),
        )
        turma = cursor.fetchone()
        if not turma or str(turma.get("id_academia")) != str(aluno.get("id_academia")):
            return jsonify({"ok": False, "msg": "Turma inválida para este aluno."}), 400

        cursor.execute(
            "SELECT 1 FROM aluno_turmas WHERE aluno_id = %s AND TurmaID = %s",
            (aluno_id, turma_id),
        )
        if cursor.fetchone():
            return jsonify({"ok": False, "msg": "Aluno já matriculado nesta turma."}), 400
        if aluno.get("TurmaID") and int(aluno.get("TurmaID")) == int(turma_id):
            return jsonify({"ok": False, "msg": "Aluno já matriculado nesta turma."}), 400

        idade_min = turma.get("IdadeMin")
        idade_max = turma.get("IdadeMax")
        if not excecao and (idade_min is not None or idade_max is not None):
            idade_aluno = _idade_anos_completa(aluno.get("data_nascimento"))
            if idade_aluno is None:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "msg": "Aluno sem data de nascimento. Informe a data ou use exceção de idade.",
                        }
                    ),
                    400,
                )
            imin = int(idade_min) if idade_min is not None else 0
            imax = int(idade_max) if idade_max is not None else 999
            if idade_aluno < imin or idade_aluno > imax:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "msg": f"Idade fora da faixa da turma ({imin}–{imax} anos). Marque exceção se aplicável.",
                        }
                    ),
                    400,
                )

        hoje = date.today()
        plano_id = None
        valor_plano = 0.0
        mes_ini = hoje.month
        ano_ref = hoje.year
        dia_venc = 10
        if gerar_mens:
            try:
                plano_id = int(data.get("mensalidade_id"))
            except (TypeError, ValueError):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "msg": "Selecione o plano de mensalidade ou desmarque a opção.",
                        }
                    ),
                    400,
                )
            cursor.execute(
                "SELECT id, nome, valor FROM mensalidades WHERE id = %s AND id_academia = %s",
                (plano_id, aluno.get("id_academia")),
            )
            plano_row = cursor.fetchone()
            if not plano_row:
                return jsonify({"ok": False, "msg": "Plano não encontrado."}), 400
            valor_plano = float(plano_row.get("valor", 0) or 0)
            ano_ref = int(data.get("ano_ref") or hoje.year)
            mes_ini = int(data.get("mes_inicial") or hoje.month)
            if mes_ini < 1 or mes_ini > 12:
                mes_ini = hoje.month
            if ano_ref < 2000 or ano_ref > 2100:
                ano_ref = hoje.year
            dia_venc = min(31, max(1, int(data.get("dia_vencimento") or 10)))

        cursor.execute(
            "INSERT INTO aluno_turmas (aluno_id, TurmaID) VALUES (%s, %s)",
            (aluno_id, turma_id),
        )
        if not aluno.get("TurmaID"):
            cursor.execute(
                "UPDATE alunos SET TurmaID = %s WHERE id = %s",
                (turma_id, aluno_id),
            )

        msg_extra = []
        if gerar_mens and plano_id:
            dias_por_mes = {
                1: 31,
                2: 28,
                3: 31,
                4: 30,
                5: 31,
                6: 30,
                7: 31,
                8: 31,
                9: 30,
                10: 31,
                11: 31,
                12: 31,
            }
            dia = min(dia_venc, dias_por_mes.get(mes_ini, 28))
            data_venc = date(ano_ref, mes_ini, dia)
            data_venc_s = data_venc.strftime("%Y-%m-%d")
            cursor.execute(
                """
                SELECT 1 FROM mensalidade_aluno
                WHERE aluno_id = %s AND mensalidade_id = %s
                AND data_vencimento = %s AND status != 'cancelado'
                """,
                (aluno_id, plano_id, data_venc_s),
            )
            if cursor.fetchone():
                msg_extra.append(
                    f"Já existia cobrança em {mes_ini:02d}/{ano_ref}; nenhuma mensalidade nova."
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO mensalidade_aluno (mensalidade_id, aluno_id, turma_id, data_vencimento, valor, status)
                    VALUES (%s, %s, %s, %s, %s, 'pendente')
                    """,
                    (plano_id, aluno_id, turma_id, data_venc_s, valor_plano),
                )
                msg_extra.append(f"Mensalidade gerada ({mes_ini:02d}/{ano_ref}).")

        db.commit()
        out = f'Matriculado em "{turma.get("Nome") or "turma"}".'
        if msg_extra:
            out += " " + " ".join(msg_extra)
        return jsonify({"ok": True, "msg": out})
    except Exception as e:
        db.rollback()
        return jsonify({"ok": False, "msg": str(e)}), 500
    finally:
        cursor.close()
        db.close()


def _voltar_da_matricula(padrao=None):
    """Destino do 'Concluir'/'Fazer depois': o `next` da URL, se for interno."""
    destino = (request.values.get("next") or "").strip()
    if destino.startswith("/") and "//" not in destino:
        return destino
    return padrao or url_for("alunos.lista_alunos")


def _turmas_para_matricula(cursor, id_academia, aluno_id, idade_aluno):
    """Turmas da academia com horário, faixa etária, vagas e modalidades."""
    cursor.execute(
        """
        SELECT TurmaID, Nome, DiasHorario, dias_semana, hora_inicio, hora_fim,
               IdadeMin, IdadeMax, Capacidade, controla_limite
        FROM turmas WHERE id_academia = %s ORDER BY Nome
        """,
        (id_academia,),
    )
    turmas = cursor.fetchall() or []
    if not turmas:
        return []

    ids = [t["TurmaID"] for t in turmas]
    ph = ",".join(["%s"] * len(ids))

    ocupacao = {}
    cursor.execute(
        f"SELECT TurmaID, COUNT(DISTINCT aluno_id) AS c FROM aluno_turmas "
        f"WHERE TurmaID IN ({ph}) GROUP BY TurmaID",
        tuple(ids),
    )
    for r in cursor.fetchall() or []:
        ocupacao[r["TurmaID"]] = r["c"] or 0

    mods_por_turma = {}
    try:
        cursor.execute(
            f"SELECT tm.turma_id, m.id, m.nome FROM turma_modalidades tm "
            f"JOIN modalidade m ON m.id = tm.modalidade_id "
            f"WHERE tm.turma_id IN ({ph}) ORDER BY m.nome",
            tuple(ids),
        )
        for r in cursor.fetchall() or []:
            mods_por_turma.setdefault(r["turma_id"], []).append(
                {"id": r["id"], "nome": r["nome"]}
            )
    except Exception:
        mods_por_turma = {}

    nomes_dias = ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"]
    for t in turmas:
        dias_raw = str(t.get("dias_semana") or "")
        dias = [int(x) for x in dias_raw.replace(";", ",").split(",")
                if x.strip().isdigit() and 0 <= int(x) <= 6]
        hi, hf = t.get("hora_inicio"), t.get("hora_fim")
        hi_s = hi.strftime("%H:%M") if hasattr(hi, "strftime") else (str(hi)[:5] if hi else "")
        hf_s = hf.strftime("%H:%M") if hasattr(hf, "strftime") else (str(hf)[:5] if hf else "")
        if dias and hi_s and hf_s:
            t["horario"] = f"{', '.join(nomes_dias[d] for d in sorted(dias))} · {hi_s} às {hf_s}"
        else:
            t["horario"] = t.get("DiasHorario") or ""

        imin, imax = t.get("IdadeMin"), t.get("IdadeMax")
        if imin is not None and imax is not None:
            t["faixa"] = f"{int(imin)} a {int(imax)} anos"
        elif imin is not None:
            t["faixa"] = f"a partir de {int(imin)} anos"
        elif imax is not None:
            t["faixa"] = f"até {int(imax)} anos"
        else:
            t["faixa"] = ""
        t["fora_da_faixa"] = bool(
            idade_aluno is not None
            and (imin is not None or imax is not None)
            and (idade_aluno < int(imin or 0) or idade_aluno > int(imax if imax is not None else 999))
        )

        cnt = ocupacao.get(t["TurmaID"], 0)
        cap = t.get("Capacidade") or 0
        t["ocupacao"] = f"{cnt}/{cap}" if (t.get("controla_limite") and cap > 0) else ""
        t["lotada"] = bool(t.get("controla_limite") and cap > 0 and cnt >= cap)
        t["modalidades"] = mods_por_turma.get(t["TurmaID"], [])
        t["modalidade_ids"] = [m["id"] for m in t["modalidades"]]
    return turmas


@bp_alunos.route("/matricula/<int:aluno_id>", methods=["GET", "POST"])
@login_required
def matricula_inicial(aluno_id):
    """Turma, modalidade e primeira mensalidade de um aluno, numa tela só."""
    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT id, nome, id_academia, data_nascimento, TurmaID, foto
               FROM alunos WHERE id = %s""",
            (aluno_id,),
        )
        aluno = cursor.fetchone()
        if not aluno:
            flash("Aluno não encontrado.", "danger")
            return redirect(url_for("alunos.lista_alunos"))
        id_acad = aluno.get("id_academia")
        if not _pode_gerenciar_aluno_academia(id_acad):
            flash("Sem permissão para matricular este aluno.", "danger")
            return redirect(url_for("alunos.lista_alunos"))

        hoje = date.today()

        if request.method == "POST":
            turma_ids = [int(x) for x in request.form.getlist("turma_ids")
                         if str(x).strip().isdigit()]
            modalidade_ids = [int(x) for x in request.form.getlist("modalidade_ids")
                              if str(x).strip().isdigit()]
            excecao = str(request.form.get("excecao_idade") or "").strip() in ("1", "on", "true")
            gerar_mens = str(request.form.get("gerar_mensalidade") or "").strip() in ("1", "on", "true")

            # Turmas: só as da própria academia, e a idade tem que bater (ou o
            # gestor assumir a exceção explicitamente).
            turmas_validas = []
            if turma_ids:
                ph = ",".join(["%s"] * len(turma_ids))
                cursor.execute(
                    f"SELECT TurmaID, Nome, IdadeMin, IdadeMax FROM turmas "
                    f"WHERE TurmaID IN ({ph}) AND id_academia = %s",
                    tuple(turma_ids) + (id_acad,),
                )
                turmas_validas = cursor.fetchall() or []
            if len(turmas_validas) != len(set(turma_ids)):
                flash("Alguma turma escolhida não pertence à academia do aluno.", "danger")
                return redirect(url_for("alunos.matricula_inicial", aluno_id=aluno_id,
                                        next=request.form.get("next")))

            if not excecao:
                idade = _idade_anos_completa(aluno.get("data_nascimento"))
                for t in turmas_validas:
                    imin, imax = t.get("IdadeMin"), t.get("IdadeMax")
                    if imin is None and imax is None:
                        continue
                    if idade is None:
                        flash(
                            f'A turma "{t.get("Nome")}" tem faixa etária e o aluno está sem '
                            "data de nascimento. Informe a data ou marque a exceção de idade.",
                            "danger",
                        )
                        return redirect(url_for("alunos.matricula_inicial", aluno_id=aluno_id,
                                                next=request.form.get("next")))
                    lo = int(imin) if imin is not None else 0
                    hi = int(imax) if imax is not None else 999
                    if idade < lo or idade > hi:
                        flash(
                            f'O aluno tem {idade} anos e a turma "{t.get("Nome")}" atende '
                            f"de {lo} a {hi}. Marque a exceção de idade para matricular assim mesmo.",
                            "danger",
                        )
                        return redirect(url_for("alunos.matricula_inicial", aluno_id=aluno_id,
                                                next=request.form.get("next")))

            # Modalidades: idem, só as oferecidas neste contexto.
            modalidades_validas = []
            if modalidade_ids:
                cursor.execute(
                    """SELECT ac.id_associacao FROM academias ac WHERE ac.id = %s""",
                    (id_acad,),
                )
                _r = cursor.fetchone()
                _assoc = _r.get("id_associacao") if _r else None
                permitidas = {
                    m["id"] for m in _carregar_modalidades_form(cursor, id_acad, _assoc)
                }
                modalidades_validas = [m for m in modalidade_ids if m in permitidas]

            plano = None
            escopo = (request.form.get("escopo_mensalidade") or "mes").strip()
            ano_ref, mes_ini, dia_venc = hoje.year, hoje.month, 10
            if gerar_mens:
                plano_id = request.form.get("mensalidade_id", type=int)
                if not plano_id:
                    flash("Escolha o plano de mensalidade ou desmarque a geração de cobrança.", "danger")
                    return redirect(url_for("alunos.matricula_inicial", aluno_id=aluno_id,
                                            next=request.form.get("next")))
                cursor.execute(
                    "SELECT id, nome, valor FROM mensalidades WHERE id = %s AND id_academia = %s",
                    (plano_id, id_acad),
                )
                plano = cursor.fetchone()
                if not plano:
                    flash("Plano de mensalidade não encontrado nesta academia.", "danger")
                    return redirect(url_for("alunos.matricula_inicial", aluno_id=aluno_id,
                                            next=request.form.get("next")))
                ano_ref = request.form.get("ano_ref", type=int) or hoje.year
                mes_ini = request.form.get("mes_inicial", type=int) or hoje.month
                dia_venc = min(31, max(1, request.form.get("dia_vencimento", type=int) or 10))
                if not (1 <= mes_ini <= 12):
                    mes_ini = hoje.month
                if not (2000 <= ano_ref <= 2100):
                    ano_ref = hoje.year

            # --------------------------------------------------------- gravar
            # O que já havia, para o aviso do fim distinguir "não mexeu" de
            # "desmarcou tudo" — as duas coisas chegam aqui como lista vazia.
            cursor.execute("SELECT TurmaID FROM aluno_turmas WHERE aluno_id = %s", (aluno_id,))
            tinha_turma = bool(cursor.fetchall()) or bool(aluno.get("TurmaID"))
            cursor.execute("SELECT 1 FROM aluno_modalidades WHERE aluno_id = %s LIMIT 1", (aluno_id,))
            tinha_modalidade = bool(cursor.fetchone())

            # Só as turmas DESTA academia: matrícula aqui não tira o aluno das
            # turmas que ele tem em outra academia.
            cursor.execute(
                """DELETE at FROM aluno_turmas at JOIN turmas t ON t.TurmaID = at.TurmaID
                   WHERE at.aluno_id = %s AND t.id_academia = %s""", (aluno_id, id_acad))
            for tid in {t["TurmaID"] for t in turmas_validas}:
                cursor.execute(
                    "INSERT IGNORE INTO aluno_turmas (aluno_id, TurmaID) VALUES (%s, %s)",
                    (aluno_id, tid),
                )
            # A coluna TurmaID é o vestígio de quando o aluno só tinha uma turma;
            # metade das telas ainda lê dela, então segue apontando para a primeira.
            turma_principal = turmas_validas[0]["TurmaID"] if turmas_validas else None
            cursor.execute("UPDATE alunos SET TurmaID = %s WHERE id = %s",
                           (turma_principal, aluno_id))

            cursor.execute("SELECT id_associacao FROM academias WHERE id = %s", (id_acad,))
            _assoc_m = (cursor.fetchone() or {}).get("id_associacao")
            grad_mod.sincronizar_modalidades(
                cursor, aluno_id, set(modalidades_validas),
                escopo={m["id"] for m in _carregar_modalidades_form(cursor, id_acad, _assoc_m)})

            # Desconto escolhido na tela: o vínculo é criado ANTES de gerar as
            # parcelas, senão `_valor_com_desconto` não teria o que enxergar e a
            # primeira mensalidade do bolsista sairia pelo valor cheio — foi
            # exatamente assim que um dependente de professor acabou cobrado.
            desconto_id = request.form.get("desconto_id", type=int)
            desconto_aplicado_nome = None
            if desconto_id:
                cursor.execute(
                    "SELECT id, nome FROM descontos WHERE id = %s AND id_academia = %s "
                    "AND COALESCE(ativo, 1) = 1",
                    (desconto_id, id_acad))
                _d = cursor.fetchone()
                if _d:
                    desconto_aplicado_nome = _d["nome"]
                    cursor.execute(
                        "SELECT id FROM aluno_desconto WHERE aluno_id = %s AND desconto_id = %s",
                        (aluno_id, desconto_id))
                    _ja = cursor.fetchone()
                    if _ja:
                        cursor.execute(
                            "UPDATE aluno_desconto SET ativo = 1 WHERE id = %s", (_ja["id"],))
                    else:
                        # A vigência começa na primeira parcela gerada, não em
                        # "hoje": matricular em setembro gerando o ano desde
                        # março deixaria as parcelas anteriores fora do
                        # desconto, porque o vínculo nasceria depois delas.
                        inicio = hoje
                        if gerar_mens:
                            try:
                                _a = request.form.get("ano_ref", type=int) or hoje.year
                                _m = request.form.get("mes_inicial", type=int) or hoje.month
                                if 1 <= _m <= 12 and 2000 <= _a <= 2100:
                                    inicio = min(hoje, date(_a, _m, 1))
                            except Exception:
                                inicio = hoje
                        cursor.execute(
                            """INSERT INTO aluno_desconto (aluno_id, desconto_id, ativo, data_inicio)
                               VALUES (%s, %s, 1, %s)""",
                            (aluno_id, desconto_id, inicio))
                    # O vínculo precisa estar COMITADO antes de gerar as
                    # parcelas: `_valor_com_desconto` abre a própria conexão e
                    # não enxergaria uma linha ainda presa nesta transação — a
                    # cobrança sairia pelo valor cheio mesmo com a bolsa
                    # escolhida na tela. Commitar aqui é seguro: o vínculo é
                    # exatamente o que o gestor pediu, e vale por si só.
                    db.commit()
                else:
                    desconto_id = None

            geradas, repetidas = 0, 0
            if gerar_mens and plano:
                valor_plano = float(plano.get("valor") or 0)
                mes_fim = 13 if escopo == "ano" else mes_ini + 1
                for mes in range(mes_ini, mes_fim):
                    dia = min(dia_venc, _DIAS_POR_MES.get(mes, 28))
                    venc = f"{ano_ref}-{mes:02d}-{dia:02d}"
                    cursor.execute(
                        """SELECT 1 FROM mensalidade_aluno
                           WHERE aluno_id = %s AND mensalidade_id = %s
                             AND data_vencimento = %s AND status != 'cancelado'""",
                        (aluno_id, plano["id"], venc),
                    )
                    if cursor.fetchone():
                        repetidas += 1
                        continue
                    # Desconto já atribuído ao aluno (Família, bolsa etc.) pode
                    # zerar a parcela; nesse caso ela nasce quitada, como na
                    # geração de cobranças do financeiro.
                    valor_final, desconto_valor, desconto_nome = valor_plano, 0.0, None
                    try:
                        from blueprints.financeiro.routes import _valor_com_desconto
                        _vi, _vd, _vf, _dn = _valor_com_desconto(
                            {"valor": valor_plano, "mensalidade_id": plano["id"],
                             "id_academia": id_acad, "data_vencimento": venc},
                            aluno_id, id_acad, hoje=date.fromisoformat(venc))
                        valor_final = float(_vf if _vf is not None else valor_plano)
                        desconto_valor = float(_vd or 0)
                        desconto_nome = _dn
                    except Exception:
                        valor_final, desconto_valor, desconto_nome = valor_plano, 0.0, None
                    if valor_final <= 0:
                        st, stp, dtp, vpg = "pago", "pago", venc, 0
                    else:
                        st, stp, dtp, vpg = "pendente", "pendente", None, None
                    # O desconto fica GRAVADO na cobrança, não só subentendido:
                    # `valor` é o que se deve de fato e `valor_original` guarda
                    # a tabela. Assim a parcela do bolsista aparece como R$ 0,00
                    # em vez de R$ 70,00 marcada como paga, e o relatório sabe
                    # quanto foi concedido.
                    cursor.execute(
                        """INSERT INTO mensalidade_aluno
                             (mensalidade_id, aluno_id, turma_id, data_vencimento, valor,
                              valor_original, desconto_aplicado, id_desconto,
                              desconto_descricao,
                              status, status_pagamento, data_pagamento, valor_pago)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (plano["id"], aluno_id, turma_principal, venc,
                         max(0.0, valor_final),
                         valor_plano if desconto_valor else None,
                         desconto_valor or 0,
                         desconto_id if desconto_valor else None,
                         desconto_nome or desconto_aplicado_nome if desconto_valor else None,
                         st, stp, dtp, vpg),
                    )
                    geradas += 1

            db.commit()

            partes = []
            if turmas_validas:
                partes.append("turma: " + ", ".join(t["Nome"] for t in turmas_validas))
            elif tinha_turma:
                partes.append("aluno retirado de todas as turmas")
            if modalidades_validas:
                partes.append(f"{len(modalidades_validas)} modalidade(s)")
            elif tinha_modalidade:
                partes.append("modalidades removidas")
            if geradas:
                partes.append(f"{geradas} mensalidade(s) gerada(s)")
            if partes:
                flash(f'Matrícula de "{aluno.get("nome")}" concluída — '
                      + "; ".join(partes) + ".", "success")
            else:
                flash(
                    f'Nada foi definido para "{aluno.get("nome")}": ele segue sem turma, '
                    "sem modalidade e sem mensalidade.",
                    "warning",
                )
            if repetidas:
                flash(f"{repetidas} competência(s) já tinham cobrança e não foram duplicadas.",
                      "warning")
            return redirect(_voltar_da_matricula())

        # ------------------------------------------------------------- GET
        idade = _idade_anos_completa(aluno.get("data_nascimento"))
        turmas = _turmas_para_matricula(cursor, id_acad, aluno_id, idade)

        cursor.execute("SELECT id_associacao FROM academias WHERE id = %s", (id_acad,))
        _r = cursor.fetchone()
        modalidades = _carregar_modalidades_form(cursor, id_acad, _r.get("id_associacao") if _r else None)

        cursor.execute(
            "SELECT TurmaID FROM aluno_turmas WHERE aluno_id = %s", (aluno_id,)
        )
        turmas_sel = {r["TurmaID"] for r in cursor.fetchall() or []}
        if aluno.get("TurmaID"):
            turmas_sel.add(aluno["TurmaID"])
        cursor.execute(
            "SELECT modalidade_id FROM aluno_modalidades WHERE aluno_id = %s", (aluno_id,)
        )
        modalidades_sel = {r["modalidade_id"] for r in cursor.fetchall() or []}

        cursor.execute(
            "SELECT id, nome, valor FROM mensalidades "
            "WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
            (id_acad,),
        )
        planos = filtrar_planos(cursor, cursor.fetchall() or [], id_acad)

        cursor.execute(
            """SELECT 1 FROM mensalidade_aluno
               WHERE aluno_id = %s AND status != 'cancelado' LIMIT 1""",
            (aluno_id,),
        )
        ja_tem_mensalidade = bool(cursor.fetchone())

        # Descontos da academia. Sem isto a tela gerava a primeira mensalidade
        # pelo valor cheio mesmo para bolsista: o desconto só valia se JÁ
        # houvesse vínculo, e aluno recém-promovido nunca tem — era preciso
        # lembrar de criar o vínculo em outra tela antes de matricular.
        descontos = []
        try:
            cursor.execute(
                """SELECT id, nome, tipo, valor,
                          COALESCE(aplicar_apenas_pagamento_em_dia, 0) AS so_em_dia
                   FROM descontos
                   WHERE id_academia = %s AND COALESCE(ativo, 1) = 1
                   ORDER BY nome""", (id_acad,))
            descontos = cursor.fetchall() or []
        except Exception:
            descontos = []

        # Desconto que o aluno já tem, para a tela vir marcada em vez de
        # oferecer um segundo vínculo do mesmo benefício.
        desconto_atual = None
        try:
            cursor.execute(
                """SELECT ad.desconto_id FROM aluno_desconto ad
                   WHERE ad.aluno_id = %s AND ad.ativo = 1
                   ORDER BY ad.id DESC LIMIT 1""", (aluno_id,))
            _r = cursor.fetchone()
            desconto_atual = _r.get("desconto_id") if _r else None
        except Exception:
            desconto_atual = None

        return render_template(
            "alunos/matricula_inicial.html",
            aluno=aluno,
            idade=idade,
            turmas=turmas,
            turmas_sel=turmas_sel,
            modalidades=modalidades,
            modalidades_sel=modalidades_sel,
            planos=planos,
            descontos=descontos,
            desconto_atual=desconto_atual,
            ja_tem_mensalidade=ja_tem_mensalidade,
            meses=MESES_MATRICULA,
            mes_atual=hoje.month,
            ano_atual=hoje.year,
            voltar_url=_voltar_da_matricula(),
        )
    except Exception as e:
        db.rollback()
        current_app.logger.exception("Erro na matrícula do aluno %s", aluno_id)
        flash(f"Erro ao matricular: {e}", "danger")
        return redirect(_voltar_da_matricula())
    finally:
        cursor.close()
        db.close()
