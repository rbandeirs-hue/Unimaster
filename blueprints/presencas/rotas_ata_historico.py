"""Ata de presença (tela e impressão), histórico e relatório por aluno.
Mesmo blueprint de presenças."""
from flask import render_template, request, redirect, url_for, flash, session, jsonify
from flask_login import login_required, current_user
from config import get_db_connection
from utils.multimodalidade import sql_turmas_da_academia
from datetime import date, datetime
from utils.graduacao_modalidade import sql_join_faixa as _join_faixa

from .presencas import (  # noqa: F401  (compartilhado com presencas.py)
    DIAS_SEMANA_PT, MESES_PT, _garantir_tabela_presencas_avulsas,
    _get_academia_filtro_presencas, _get_ids_turmas_professor, _get_todos_professor_ids,
    bp_presencas,
)


def _aluno_visivel(cursor, aluno_id, academia_id):
    """True se o aluno é da academia validada do usuário (admin: qualquer um).

    Sem academia válida nega: o `if academia_id and ...` antigo liberava tudo
    quando vinha `?academia_id=` de uma academia alheia ou inexistente.
    """
    if current_user.has_role("admin"):
        return True
    from utils.alunos_academias import aluno_vinculado_a_academia
    return bool(academia_id) and aluno_vinculado_a_academia(cursor, aluno_id, academia_id)


# ======================================================
# 🔹 Ata de Presença
# ======================================================
@bp_presencas.route('/ata_presenca', methods=['GET'])
@login_required
def ata_presenca():
    academia_id = _get_academia_filtro_presencas()
    modo_professor = session.get("modo_painel") == "professor"
    ids_turmas_professor = set()
    if modo_professor:
        ids_prof = _get_todos_professor_ids()
        ids_turmas_professor = _get_ids_turmas_professor(ids_prof)

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    hoje = datetime.today()
    mes_selecionado = int(request.args.get('mes', hoje.month))
    ano_selecionado = int(request.args.get('ano', hoje.year))
    turma_selecionada = int(request.args.get('turma', 0))

    try:
        if academia_id:
            try:
                _sql_t, _pr_t = sql_turmas_da_academia(academia_id)
                cursor.execute(_sql_t, _pr_t)
            except Exception:
                cursor.execute("SELECT TurmaID, Nome FROM turmas ORDER BY Nome")
        else:
            cursor.execute("SELECT TurmaID, Nome FROM turmas ORDER BY Nome")
        turmas_raw = cursor.fetchall()
        if modo_professor and ids_turmas_professor:
            turmas_raw = [t for t in turmas_raw if t['TurmaID'] in ids_turmas_professor]
        turmas = {t['TurmaID']: t['Nome'] for t in turmas_raw}
    except Exception:
        turmas = {}

    try:
        if academia_id:
            cursor.execute("SELECT id, nome, TurmaID FROM alunos WHERE id_academia = %s ORDER BY nome", (academia_id,))
        else:
            cursor.execute("SELECT id, nome, TurmaID FROM alunos ORDER BY nome")
        alunos = cursor.fetchall()
        if modo_professor and ids_turmas_professor:
            ph = ",".join(["%s"] * len(ids_turmas_professor))
            ids_list = list(ids_turmas_professor)
            cursor.execute(
                f"""SELECT DISTINCT a.id FROM alunos a
                   WHERE a.TurmaID IN ({ph}) OR a.id IN (SELECT aluno_id FROM aluno_turmas WHERE TurmaID IN ({ph}))""",
                ids_list + ids_list,
            )
            ids_ok = {r["id"] for r in cursor.fetchall()}
            alunos = [a for a in alunos if a["id"] in ids_ok]
    except Exception:
        alunos = []
    alunos_por_turma = {}
    for a in alunos:
        alunos_por_turma.setdefault(a.get('TurmaID'), []).append(a)

    presencas = []
    registros_aula_meta = []
    try:
        query = """
            SELECT p.data_presenca, p.horario_aula, p.aluno_id, p.presente,
                   COALESCE(u.nome, p.responsavel_nome, '-') AS responsavel,
                   COALESCE(p.turma_id, a.TurmaID) AS TurmaID,
                   a.nome AS aluno_nome,
                   a.TurmaID AS turma_origem_id,
                   t_origem.Nome AS turma_origem_nome,
                   p.registrado_em
            FROM presencas p
            JOIN alunos a ON a.id = p.aluno_id
            LEFT JOIN usuarios u ON u.id = p.responsavel_id
            LEFT JOIN turmas t_origem ON t_origem.TurmaID = a.TurmaID
            WHERE YEAR(p.data_presenca) = %s
        """
        params = [ano_selecionado]
        if mes_selecionado != 0:
            query += " AND MONTH(p.data_presenca) = %s"
            params.append(mes_selecionado)
        if turma_selecionada != 0:
            query += " AND COALESCE(p.turma_id, a.TurmaID) = %s"
            params.append(turma_selecionada)
        if modo_professor and ids_turmas_professor:
            ph = ",".join(["%s"] * len(ids_turmas_professor))
            ids_list = list(ids_turmas_professor)
            query += f" AND COALESCE(p.turma_id, a.TurmaID) IN ({ph})"
            params.extend(ids_list)
        if academia_id:
            query += " AND a.id_academia = %s"
            params.append(academia_id)
        query += " ORDER BY p.data_presenca, TurmaID, p.horario_aula"
        cursor.execute(query, tuple(params))
        presencas = cursor.fetchall()
    except Exception as e:
        flash(f"Erro ao carregar presenças: {e}", "danger")

    try:
        query_meta = """
            SELECT turma_id, data_aula, horario_aula, observacao, plano_aula_texto,
                   plano_aula_arquivo, plano_aula_arquivo_original
            FROM registros_aula_presenca
            WHERE YEAR(data_aula) = %s
        """
        params_meta = [ano_selecionado]
        if mes_selecionado != 0:
            query_meta += " AND MONTH(data_aula) = %s"
            params_meta.append(mes_selecionado)
        if turma_selecionada != 0:
            query_meta += " AND turma_id = %s"
            params_meta.append(turma_selecionada)
        if modo_professor and ids_turmas_professor:
            ph = ",".join(["%s"] * len(ids_turmas_professor))
            ids_list = list(ids_turmas_professor)
            query_meta += f" AND turma_id IN ({ph})"
            params_meta.extend(ids_list)
        if academia_id:
            query_meta += " AND academia_id = %s"
            params_meta.append(academia_id)
        query_meta += " ORDER BY data_aula, turma_id, horario_aula"
        cursor.execute(query_meta, tuple(params_meta))
        registros_aula_meta = cursor.fetchall() or []
    except Exception:
        registros_aula_meta = []

    presencas_avulsas_rows = []
    try:
        _garantir_tabela_presencas_avulsas(cursor)
        db.commit()
    except Exception:
        db.rollback()
    try:
        query_av = """
            SELECT id, turma_id, data_aula, horario_aula, nome, foto, presente,
                   COALESCE(responsavel_nome, '-') AS responsavel, criado_em
            FROM presencas_avulsas
            WHERE YEAR(data_aula) = %s
        """
        params_av = [ano_selecionado]
        if mes_selecionado != 0:
            query_av += " AND MONTH(data_aula) = %s"
            params_av.append(mes_selecionado)
        if turma_selecionada != 0:
            query_av += " AND turma_id = %s"
            params_av.append(turma_selecionada)
        if modo_professor and ids_turmas_professor:
            ph = ",".join(["%s"] * len(ids_turmas_professor))
            ids_list = list(ids_turmas_professor)
            query_av += f" AND turma_id IN ({ph})"
            params_av.extend(ids_list)
        if academia_id:
            query_av += " AND academia_id = %s"
            params_av.append(academia_id)
        query_av += " ORDER BY data_aula, turma_id, horario_aula, nome"
        cursor.execute(query_av, tuple(params_av))
        presencas_avulsas_rows = cursor.fetchall() or []
    except Exception:
        presencas_avulsas_rows = []

    db.close()

    presencas_por_data = {}
    for p in presencas:
        dp = p.get('data_presenca')
        if not dp:
            continue
        data_str = dp.strftime("%d/%m/%Y") if hasattr(dp, 'strftime') else str(dp)
        turma_id = p.get('TurmaID')
        horario_valor = p.get("horario_aula")
        horario_str = (
            horario_valor.strftime("%H:%M")
            if hasattr(horario_valor, "strftime")
            else str(horario_valor or "00:00:00")[:5]
        )
        horario_token = horario_str.replace(":", "")
        registro_key = f"{turma_id}_{horario_token}"
        if data_str not in presencas_por_data:
            presencas_por_data[data_str] = {}
        if registro_key not in presencas_por_data[data_str]:
            presencas_por_data[data_str][registro_key] = {
                'turma_id': turma_id,
                'horario_aula': horario_str,
                'presentes': [],
                'responsavel': p.get('responsavel', '-'),
                'registros_em': [],
                'alunos': [],
                'observacao': None,
                'plano_aula_texto': None,
                'plano_aula_arquivo': None,
                'plano_aula_arquivo_original': None,
            }
        # Garante presença de alunos registrados na chamada,
        # inclusive alunos de outras turmas.
        alunos_registro = presencas_por_data[data_str][registro_key]['alunos']
        ids_no_registro = {a.get("id") for a in alunos_registro}
        aluno_id = p.get('aluno_id')
        if aluno_id and aluno_id not in ids_no_registro:
            turma_origem_id = p.get("turma_origem_id")
            turma_ata_id = turma_id
            alunos_registro.append({
                "id": aluno_id,
                "nome": p.get("aluno_nome"),
                "aluno_outra_turma": bool(
                    turma_origem_id and turma_ata_id and int(turma_origem_id) != int(turma_ata_id)
                ),
                "turma_origem_nome": p.get("turma_origem_nome"),
            })
        if p.get('presente') == 1:
            presencas_por_data[data_str][registro_key]['presentes'].append(p.get('aluno_id'))
        reg_em = p.get('registrado_em')
        if reg_em:
            presencas_por_data[data_str][registro_key]['registros_em'].append(reg_em)

    for av in presencas_avulsas_rows:
        dp = av.get("data_aula")
        if not dp:
            continue
        data_str = dp.strftime("%d/%m/%Y") if hasattr(dp, "strftime") else str(dp)
        turma_id = av.get("turma_id")
        horario_valor = av.get("horario_aula")
        horario_str = (
            horario_valor.strftime("%H:%M")
            if hasattr(horario_valor, "strftime")
            else str(horario_valor or "00:00:00")[:5]
        )
        horario_token = horario_str.replace(":", "")
        registro_key = f"{turma_id}_{horario_token}"
        if data_str not in presencas_por_data:
            presencas_por_data[data_str] = {}
        if registro_key not in presencas_por_data[data_str]:
            presencas_por_data[data_str][registro_key] = {
                "turma_id": turma_id,
                "horario_aula": horario_str,
                "presentes": [],
                "responsavel": av.get("responsavel", "-"),
                "registros_em": [],
                "alunos": [],
                "observacao": None,
                "plano_aula_texto": None,
                "plano_aula_arquivo": None,
                "plano_aula_arquivo_original": None,
            }
        reg = presencas_por_data[data_str][registro_key]
        if av.get("criado_em"):
            reg.setdefault("registros_em", [])
            reg["registros_em"].append(av["criado_em"])
        av_key = f"avulso_{av['id']}"
        alunos_registro = reg["alunos"]
        ids_no_registro = {a.get("id") for a in alunos_registro}
        if av_key not in ids_no_registro:
            alunos_registro.append(
                {
                    "id": av_key,
                    "nome": av.get("nome") or "",
                    "foto": av.get("foto"),
                    "presenca_avulsa": True,
                    "aluno_outra_turma": False,
                }
            )
        if av.get("presente") == 1 and av_key not in reg["presentes"]:
            reg["presentes"].append(av_key)

    # Enriquecer registros com observação/plano da aula
    for meta in registros_aula_meta:
        data_meta = meta.get("data_aula")
        if not data_meta:
            continue
        data_str = data_meta.strftime("%d/%m/%Y") if hasattr(data_meta, "strftime") else str(data_meta)
        turma_id = meta.get("turma_id")
        horario_valor = meta.get("horario_aula")
        horario_str = (
            horario_valor.strftime("%H:%M")
            if hasattr(horario_valor, "strftime")
            else str(horario_valor or "00:00:00")[:5]
        )
        horario_token = horario_str.replace(":", "")
        registro_key = f"{turma_id}_{horario_token}"
        if data_str not in presencas_por_data:
            presencas_por_data[data_str] = {}
        if registro_key not in presencas_por_data[data_str]:
            presencas_por_data[data_str][registro_key] = {
                'turma_id': turma_id,
                'horario_aula': horario_str,
                'presentes': [],
                'responsavel': '-',
                'registros_em': [],
                'alunos': [],
                'observacao': None,
                'plano_aula_texto': None,
                'plano_aula_arquivo': None,
                'plano_aula_arquivo_original': None,
            }
        reg = presencas_por_data[data_str][registro_key]
        reg['observacao'] = meta.get("observacao")
        reg['plano_aula_texto'] = meta.get("plano_aula_texto")
        reg['plano_aula_arquivo'] = meta.get("plano_aula_arquivo")
        reg['plano_aula_arquivo_original'] = meta.get("plano_aula_arquivo_original")
    for data_str, turmas_d in presencas_por_data.items():
        for tid, reg in turmas_d.items():
            reg["abertura_registro"] = min(reg["registros_em"]) if reg.get("registros_em") else None
            reg.pop("registros_em", None)
            try:
                reg["alunos"].sort(key=lambda x: ((x.get("nome") or "").lower(), str(x.get("id"))))
            except (TypeError, AttributeError):
                pass

    presencas_por_mes = {}
    for data, turmas_dict in presencas_por_data.items():
        mes_ano = data[-7:] if len(data) >= 7 else data
        if mes_ano not in presencas_por_mes:
            presencas_por_mes[mes_ano] = {}
        presencas_por_mes[mes_ano][data] = turmas_dict

    try:
        def _parse_mes_ano(s):
            partes = s.split('/')
            if len(partes) >= 2:
                m, a = int(partes[0]) if partes[0].isdigit() else 1, int(partes[-1]) if partes[-1].isdigit() else 2025
                return (a, m)
            return (2025, 1)
        presencas_por_mes = dict(sorted(presencas_por_mes.items(), key=lambda x: _parse_mes_ano(x[0])))
    except (ValueError, TypeError, IndexError):
        pass

    # Números do período e rótulo do dia da semana, usados no topo da tela e nas
    # réguas que separam um dia do outro.
    resumo = {"aulas": 0, "presencas": 0, "faltas": 0, "frequencia": 0}
    dias_semana = {}
    for mes_ano, aulas_do_mes in presencas_por_mes.items():
        for data_str, turmas_dict in aulas_do_mes.items():
            resumo["aulas"] += len(turmas_dict)
            try:
                d = datetime.strptime(data_str, "%d/%m/%Y").date()
                dias_semana[data_str] = DIAS_SEMANA_PT[d.weekday()] + ("-feira" if d.weekday() < 5 else "")
            except Exception:
                dias_semana[data_str] = ""
            for reg in turmas_dict.values():
                total = len(reg.get("alunos") or [])
                presentes = len(reg.get("presentes") or [])
                resumo["presencas"] += presentes
                resumo["faltas"] += max(total - presentes, 0)
    total_reg = resumo["presencas"] + resumo["faltas"]
    resumo["frequencia"] = round(resumo["presencas"] * 100 / total_reg) if total_reg else 0

    if modo_professor:
        back_url = url_for("professor.painel_professor")
    else:
        back_url = url_for("presencas.painel_presenca", academia_id=academia_id) if academia_id else url_for("presencas.painel_presenca")

    academia = None
    if academia_id:
        try:
            db2 = get_db_connection()
            cur2 = db2.cursor(dictionary=True)
            cur2.execute("SELECT id, nome, cidade, uf FROM academias WHERE id = %s", (academia_id,))
            academia = cur2.fetchone()
            db2.close()
        except Exception:
            academia = None

    return render_template('ata_presenca.html',
                            presencas_por_mes=presencas_por_mes,
                            turmas=turmas,
                            mes=mes_selecionado,
                            ano=ano_selecionado,
                            turma_id=turma_selecionada,
                            hoje=hoje,
                            resumo=resumo,
                            dias_semana=dias_semana,
                            meses=MESES_PT,
                            periodo_label=(f"{MESES_PT[mes_selecionado]} de {ano_selecionado}" if mes_selecionado else str(ano_selecionado)),
                            back_url=back_url,
                            academia=academia,
                            academia_id=academia_id)


def _filtro_periodo_presencas(mes, ano):
    """Trecho de WHERE e parâmetros do período. mes=0 significa o ano inteiro."""
    if mes:
        return "YEAR(p.data_presenca) = %s AND MONTH(p.data_presenca) = %s", [ano, mes]
    return "YEAR(p.data_presenca) = %s", [ano]


@bp_presencas.route('/historico_presenca_lista')
@login_required
def historico_presenca_lista():
    academia_id = _get_academia_filtro_presencas()
    modo_professor = session.get("modo_painel") == "professor"
    ids_turmas_professor = set()
    if modo_professor:
        ids_prof = _get_todos_professor_ids()
        ids_turmas_professor = _get_ids_turmas_professor(ids_prof)

    hoje = datetime.today()
    mes = request.args.get("mes", type=int)
    mes = hoje.month if mes is None else max(0, min(12, mes))
    ano = max(2000, min(2100, request.args.get("ano", type=int) or hoje.year))

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    alunos = []
    aulas_periodo = 0
    try:
        if academia_id:
            cursor.execute("SELECT id, nome, foto FROM alunos WHERE id_academia = %s ORDER BY nome", (academia_id,))
        else:
            cursor.execute("SELECT id, nome, foto FROM alunos ORDER BY nome")
        alunos = cursor.fetchall()
        if modo_professor and ids_turmas_professor:
            ph = ",".join(["%s"] * len(ids_turmas_professor))
            ids_list = list(ids_turmas_professor)
            cursor.execute(
                f"""SELECT DISTINCT a.id FROM alunos a
                   WHERE a.TurmaID IN ({ph}) OR a.id IN (SELECT aluno_id FROM aluno_turmas WHERE TurmaID IN ({ph}))""",
                ids_list + ids_list,
            )
            ids_ok = {r["id"] for r in cursor.fetchall()}
            alunos = [a for a in alunos if a["id"] in ids_ok]

        ids = [a["id"] for a in alunos]
        if ids:
            ph = ",".join(["%s"] * len(ids))
            periodo_sql, periodo_params = _filtro_periodo_presencas(mes, ano)

            # Uma consulta agregada para toda a lista, em vez de uma por aluno.
            cursor.execute(
                f"""SELECT p.aluno_id,
                           COUNT(*) AS aulas,
                           SUM(p.presente = 1) AS presencas
                    FROM presencas p
                    WHERE p.aluno_id IN ({ph}) AND {periodo_sql}
                    GROUP BY p.aluno_id""",
                tuple(ids) + tuple(periodo_params),
            )
            por_aluno = {r["aluno_id"]: r for r in cursor.fetchall()}

            # Aulas do período: dias distintos com chamada registrada.
            cursor.execute(
                f"""SELECT COUNT(DISTINCT p.data_presenca) AS dias
                    FROM presencas p
                    WHERE p.aluno_id IN ({ph}) AND {periodo_sql}""",
                tuple(ids) + tuple(periodo_params),
            )
            aulas_periodo = (cursor.fetchone() or {}).get("dias") or 0

            # Turma predominante no período — a que aparece em mais chamadas.
            cursor.execute(
                f"""SELECT p.aluno_id, t.Nome AS turma_nome, t.DiasHorario AS turma_horario,
                           COUNT(*) AS c
                    FROM presencas p
                    LEFT JOIN turmas t ON t.TurmaID = p.turma_id
                    WHERE p.aluno_id IN ({ph}) AND {periodo_sql}
                    GROUP BY p.aluno_id, t.Nome, t.DiasHorario
                    ORDER BY c DESC""",
                tuple(ids) + tuple(periodo_params),
            )
            turma_por_aluno = {}
            for r in cursor.fetchall():
                turma_por_aluno.setdefault(r["aluno_id"], r)

            for a in alunos:
                dados = por_aluno.get(a["id"]) or {}
                total = int(dados.get("aulas") or 0)
                presencas = int(dados.get("presencas") or 0)
                a["aulas"] = total
                a["presencas"] = presencas
                a["faltas"] = total - presencas
                # Sem chamada no período a frequência não é 0%, é indefinida —
                # a tela mostra "—" e o aluno fica fora das médias.
                a["frequencia"] = round(presencas * 100 / total) if total else None
                turma = turma_por_aluno.get(a["id"]) or {}
                a["turma_nome"] = turma.get("turma_nome") or ""
                a["turma_horario"] = turma.get("turma_horario") or ""

            # Quem teve chamada aparece primeiro; o resto segue na lista para a
            # tela não ficar vazia quando o período ainda não tem registro.
            alunos.sort(key=lambda a: (0 if a["aulas"] else 1, a["nome"] or ""))
        else:
            for a in alunos:
                a.update({"aulas": 0, "presencas": 0, "faltas": 0, "frequencia": None,
                          "turma_nome": "", "turma_horario": ""})
    except Exception:
        alunos = []
    db.close()

    com_registro = [a for a in alunos if a["aulas"]]
    total_aulas = sum(a["aulas"] for a in com_registro)
    total_presencas = sum(a["presencas"] for a in com_registro)
    resumo = {
        "aulas_periodo": aulas_periodo,
        "frequencia_media": round(total_presencas * 100 / total_aulas) if total_aulas else 0,
        "presencas": total_presencas,
        "abaixo_60": sum(1 for a in com_registro if a["frequencia"] < 60),
        "com_registro": len(com_registro),
    }

    if modo_professor:
        back_url = url_for("professor.painel_professor")
    else:
        back_url = url_for("presencas.painel_presenca", academia_id=academia_id) if academia_id else url_for("presencas.painel_presenca")

    academia = None
    if academia_id:
        try:
            db = get_db_connection()
            cur = db.cursor(dictionary=True)
            cur.execute("SELECT id, nome FROM academias WHERE id = %s", (academia_id,))
            academia = cur.fetchone()
            db.close()
        except Exception:
            academia = None

    return render_template('presencas/historico_presenca_lista.html',
                           alunos=alunos,
                           resumo=resumo,
                           mes=mes,
                           ano=ano,
                           meses=MESES_PT,
                           periodo_label=(f"{MESES_PT[mes]} de {ano}" if mes else str(ano)),
                           hoje=hoje,
                           back_url=back_url,
                           academia=academia,
                           academia_id=academia_id)


def _marca_documento(nomes, academia_id):
    """A modalidade impressa no cabeçalho do documento.

    Ordem: o que o próprio registro diz (a turma da ata, as matrículas do
    aluno), depois a modalidade em foco, depois a única modalidade da academia.
    Quando nada responde, sai só "Unimaster".

    Não usa `identidade()` de propósito: lá o último recurso é "Judô", que faz
    sentido para a marca do shell e é exatamente o defeito aqui — foi assim que
    o relatório de um aluno de jiu-jitsu saiu escrito "Unimaster Judô".
    """
    nomes = [n for n in (nomes or []) if n]
    if nomes:
        return " · ".join(nomes)
    if not academia_id:
        return ""
    try:
        from utils.multimodalidade import contexto_id, modalidades_da_academia
        modalidades = modalidades_da_academia(academia_id)
        atual = contexto_id(academia_id)
        if atual:
            for m in modalidades:
                if m["id"] == atual:
                    return m["nome"]
        if len(modalidades) == 1:
            return modalidades[0]["nome"]
    except Exception:
        pass
    return ""


# ======================================================
# 🔹 Ata de presença — documento para impressão (uma folha por turma)
# ======================================================
@bp_presencas.route('/ata_presenca/impressao')
@login_required
def ata_presenca_impressao():
    """Matriz aluno × dia de aula do período, uma tabela por turma. É a folha que
    o professor assina — por isso sai por turma, e não por dia."""
    academia_id = _get_academia_filtro_presencas()
    modo_professor = session.get("modo_painel") == "professor"
    ids_turmas_professor = set()
    if modo_professor:
        ids_prof = _get_todos_professor_ids()
        ids_turmas_professor = _get_ids_turmas_professor(ids_prof)

    hoje = date.today()
    mes = request.args.get("mes", type=int)
    mes = hoje.month if mes is None else max(0, min(12, mes))
    ano = max(2000, min(2100, request.args.get("ano", type=int) or hoje.year))
    turma_filtro = request.args.get("turma", type=int) or 0

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    periodo_sql, periodo_params = _filtro_periodo_presencas(mes, ano)
    query = f"""
        SELECT p.data_presenca, p.horario_aula, p.presente,
               p.aluno_id, a.nome AS aluno_nome,
               COALESCE(p.turma_id, a.TurmaID) AS turma_id,
               t.Nome AS turma_nome, t.Professor AS professor
        FROM presencas p
        JOIN alunos a ON a.id = p.aluno_id
        LEFT JOIN turmas t ON t.TurmaID = COALESCE(p.turma_id, a.TurmaID)
        WHERE {periodo_sql}
    """
    params = list(periodo_params)
    if turma_filtro:
        query += " AND COALESCE(p.turma_id, a.TurmaID) = %s"
        params.append(turma_filtro)
    if academia_id:
        query += " AND a.id_academia = %s"
        params.append(academia_id)
    if modo_professor and ids_turmas_professor:
        ph = ",".join(["%s"] * len(ids_turmas_professor))
        query += f" AND COALESCE(p.turma_id, a.TurmaID) IN ({ph})"
        params.extend(list(ids_turmas_professor))
    query += " ORDER BY turma_nome, p.data_presenca, a.nome"

    try:
        cursor.execute(query, tuple(params))
        registros = cursor.fetchall() or []
    except Exception:
        registros = []

    academia = None
    if academia_id:
        try:
            cursor.execute("SELECT id, nome, cidade, uf FROM academias WHERE id = %s", (academia_id,))
            academia = cursor.fetchone()
        except Exception:
            academia = None
    db.close()

    # Cada folha da ata é de uma turma, então a marca sai da turma.
    try:
        from utils.multimodalidade import modalidades_das_turmas
        mods_turma = modalidades_das_turmas(
            {r.get("turma_id") for r in registros if r.get("turma_id")})
    except Exception:
        mods_turma = {}

    # turma -> {nome, professor, horario, datas ordenadas, alunos, marcas}
    turmas_doc = {}
    for r in registros:
        tid = r.get("turma_id")
        t = turmas_doc.setdefault(tid, {
            "id": tid,
            "nome": r.get("turma_nome") or f"Turma {tid}",
            "professor": r.get("professor") or "",
            "horarios": set(),
            "datas": set(),
            "alunos": {},
            "marcas": {},
        })
        # O MySQL devolve TIME como timedelta; str() nele vira "0:00:00", que
        # cortado dava "0:00:". Hora zerada não diz nada e fica fora do topo.
        h = r.get("horario_aula")
        if h is not None:
            if hasattr(h, "strftime"):
                hh = h.strftime("%H:%M")
            elif hasattr(h, "total_seconds"):
                seg = int(h.total_seconds())
                hh = f"{seg // 3600:02d}:{(seg % 3600) // 60:02d}"
            else:
                hh = str(h)[:5]
            if hh not in ("00:00", ""):
                t["horarios"].add(hh)
        d = r.get("data_presenca")
        if not d:
            continue
        t["datas"].add(d)
        t["alunos"][r["aluno_id"]] = r.get("aluno_nome") or ""
        t["marcas"][(r["aluno_id"], d)] = "P" if r.get("presente") == 1 else "F"

    DIAS_CURTOS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
    documentos = []
    for t in turmas_doc.values():
        datas = sorted(t["datas"])
        alunos = sorted(t["alunos"].items(), key=lambda x: (x[1] or "").lower())
        linhas = []
        total_p = 0
        for aluno_id, nome in alunos:
            celulas = [t["marcas"].get((aluno_id, d)) for d in datas]
            p = sum(1 for c in celulas if c == "P")
            f = sum(1 for c in celulas if c == "F")
            total_p += p
            linhas.append({
                "nome": nome,
                "celulas": celulas,
                "presencas": p,
                "faltas": f,
                "frequencia": round(p * 100 / (p + f)) if (p + f) else 0,
            })
        marcados = sum(1 for c in t["marcas"].values() if c in ("P", "F"))
        documentos.append({
            "turma": t["nome"],
            "marca": _marca_documento(mods_turma.get(t["id"]), academia_id),
            "professor": t["professor"],
            "horario": " / ".join(sorted(t["horarios"])),
            "colunas": [{"dia": d.strftime("%d"), "semana": DIAS_CURTOS[d.weekday()]} for d in datas],
            "linhas": linhas,
            "alunos": len(linhas),
            "aulas": len(datas),
            "presencas": total_p,
            "frequencia": round(total_p * 100 / marcados) if marcados else 0,
        })
    documentos.sort(key=lambda d: d["turma"].lower())

    return render_template(
        "presencas/ata_presenca_impressao.html",
        documentos=documentos,
        academia=academia,
        mes=mes, ano=ano, meses=MESES_PT, turma_filtro=turma_filtro,
        periodo_label=(f"{MESES_PT[mes]} de {ano}" if mes else str(ano)),
        emitido_em=hoje.strftime("%d/%m/%Y"),
        academia_id=academia_id,
    )


@bp_presencas.route('/presencas/relatorio/<int:aluno_id>')
@login_required
def relatorio_presenca_aluno(aluno_id):
    """Folha de presença do aluno no período, no formato de documento — é o que
    sai ao imprimir a ficha e ao gerar o PDF pelo navegador."""
    academia_id = _get_academia_filtro_presencas()
    modo_professor = session.get("modo_painel") == "professor"

    hoje = date.today()
    mes = request.args.get("mes", type=int)
    mes = hoje.month if mes is None else max(0, min(12, mes))
    ano = max(2000, min(2100, request.args.get("ano", type=int) or hoje.year))

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    cursor.execute(
        f"""SELECT a.id, a.nome, a.id_academia, a.data_matricula,
                  g.faixa AS faixa, g.graduacao AS graduacao,
                  ac.nome AS academia_nome, ac.cidade AS academia_cidade, ac.uf AS academia_uf
           FROM alunos a
           {_join_faixa()}
           LEFT JOIN academias ac ON ac.id = a.id_academia
           WHERE a.id = %s""",
        (aluno_id,),
    )
    aluno = cursor.fetchone()
    if not aluno:
        db.close()
        flash("Aluno não encontrado.", "danger")
        return redirect(url_for("presencas.painel_presenca"))
    if not _aluno_visivel(cursor, aluno_id, academia_id):
        db.close()
        flash("Você não tem permissão para ver este aluno.", "danger")
        return redirect(url_for("presencas.painel_presenca"))

    periodo_sql, periodo_params = _filtro_periodo_presencas(mes, ano)
    cursor.execute(
        f"""SELECT p.data_presenca, p.presente, p.horario_aula,
                   t.Nome AS turma_nome, t.DiasHorario AS turma_horario, t.Professor AS professor
            FROM presencas p
            LEFT JOIN turmas t ON t.TurmaID = p.turma_id
            WHERE p.aluno_id = %s AND {periodo_sql}
            ORDER BY p.data_presenca""",
        tuple([aluno_id] + periodo_params),
    )
    registros = cursor.fetchall()
    db.close()

    aulas = []
    for r in registros:
        d = r.get("data_presenca")
        aulas.append({
            "data": d.strftime("%d/%m/%Y") if d else "",
            "dia": DIAS_SEMANA_PT[d.weekday()] if d else "",
            "turma": r.get("turma_nome") or "—",
            "horario": r.get("turma_horario") or "",
            "presente": r.get("presente") == 1,
        })

    total = len(aulas)
    presencas_total = sum(1 for a in aulas if a["presente"])
    resumo = {
        "aulas": total,
        "presencas": presencas_total,
        "faltas": total - presencas_total,
        "frequencia": round(presencas_total * 100 / total) if total else 0,
    }

    # Turma e professor predominantes no período, para o cabeçalho do documento.
    contagem = {}
    for r in registros:
        chave = (r.get("turma_nome") or "", r.get("turma_horario") or "", r.get("professor") or "")
        contagem[chave] = contagem.get(chave, 0) + 1
    turma_nome, turma_horario, professor = max(contagem, key=contagem.get) if contagem else ("", "", "")

    # A marca do documento é a do aluno: quem faz jiu-jitsu não recebe uma
    # folha escrita "Judô".
    try:
        from utils.multimodalidade import nomes_modalidades_do_aluno
        _mods_aluno = nomes_modalidades_do_aluno(aluno_id)
    except Exception:
        _mods_aluno = []
    marca = _marca_documento(_mods_aluno, (aluno or {}).get("id_academia"))

    return render_template(
        "presencas/relatorio_presenca_aluno.html",
        aluno=aluno, aulas=aulas, resumo=resumo, marca=marca,
        turma_nome=turma_nome, turma_horario=turma_horario, professor=professor,
        mes=mes, ano=ano, meses=MESES_PT,
        periodo_label=(f"{MESES_PT[mes]} de {ano}" if mes else str(ano)),
        emitido_em=hoje.strftime("%d/%m/%Y"),
        academia_id=academia_id,
        modo_professor=modo_professor,
    )


# ======================================================
# 🔹 Histórico de Presença (Endpoint AJAX)
# ======================================================
@bp_presencas.route('/historico_presenca_ajax/<int:aluno_id>')
@login_required
def historico_presenca_ajax(aluno_id):
    academia_id = _get_academia_filtro_presencas()
    modo_professor = session.get("modo_painel") == "professor"
    ids_turmas_professor = set()
    if modo_professor:
        ids_prof = _get_todos_professor_ids()
        ids_turmas_professor = _get_ids_turmas_professor(ids_prof)

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    cursor.execute("SELECT id, nome, id_academia, TurmaID FROM alunos WHERE id = %s", (aluno_id,))
    aluno = cursor.fetchone()
    if not aluno:
        db.close()
        return jsonify({"erro": "Aluno não encontrado."}), 404
    if not _aluno_visivel(cursor, aluno_id, academia_id):
        db.close()
        return jsonify({"erro": "Acesso negado."}), 403
    if modo_professor and ids_turmas_professor:
        aluno_turma_ok = aluno.get("TurmaID") in ids_turmas_professor
        if not aluno_turma_ok:
            cursor.execute(
                "SELECT 1 FROM aluno_turmas WHERE aluno_id = %s AND TurmaID IN (%s)" % (aluno_id, ",".join(["%s"] * len(ids_turmas_professor))),
                tuple(ids_turmas_professor),
            )
            aluno_turma_ok = cursor.fetchone() is not None
        if not aluno_turma_ok:
            db.close()
            return jsonify({"erro": "Acesso negado."}), 403

    mes = int(request.args.get('mes', 0))
    ano = int(request.args.get('ano', datetime.today().year))

    # Aula a aula do período, com a turma de cada chamada — é o que o painel
    # lateral do histórico desenha (um quadradinho por dia).
    periodo_sql, periodo_params = _filtro_periodo_presencas(mes, ano)
    cursor.execute(
        f"""SELECT p.data_presenca, p.presente, p.horario_aula,
                   t.Nome AS turma_nome, t.DiasHorario AS turma_horario
            FROM presencas p
            LEFT JOIN turmas t ON t.TurmaID = p.turma_id
            WHERE p.aluno_id = %s AND {periodo_sql}
            ORDER BY p.data_presenca""",
        tuple([aluno_id] + periodo_params),
    )
    registros = cursor.fetchall()
    db.close()

    total = len(registros)
    total_presenca = sum(1 for r in registros if r.get('presente') == 1)

    # Turma predominante: a que aparece em mais chamadas do período.
    contagem = {}
    for r in registros:
        chave = (r.get("turma_nome") or "", r.get("turma_horario") or "")
        contagem[chave] = contagem.get(chave, 0) + 1
    turma_nome, turma_horario = max(contagem, key=contagem.get) if contagem else ("", "")

    return jsonify({
        "aluno_id": aluno_id,
        "nome": aluno.get("nome") or "",
        "turma_nome": turma_nome,
        "turma_horario": turma_horario,
        "aulas": total,
        "presencas": total_presenca,
        "faltas": total - total_presenca,
        "frequencia": round(total_presenca * 100 / total) if total else 0,
        "dias": [
            {
                "dia": r["data_presenca"].day,
                "data": r["data_presenca"].strftime("%d/%m/%Y"),
                "presente": r.get("presente") == 1,
            }
            for r in registros if r.get("data_presenca")
        ],
    })
