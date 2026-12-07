# ======================================================
# 🧩 Blueprint: Painel do Aluno
# ======================================================

from flask import Blueprint, render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from datetime import datetime, date
from dateutil.relativedelta import relativedelta

from blueprints.presencas.presencas import _garantir_tabela_presencas_observacao_aluno
from utils.graduacao_modalidade import sql_join_faixa as _join_faixa
from utils.acesso_academia import sql_papel_na_academia as _papel_acad


bp_painel_aluno = Blueprint(
    "painel_aluno",
    __name__,
    url_prefix="/painel_aluno"
)


def _get_aluno():
    """Retorna o aluno vinculado ao usuário ou None."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM alunos WHERE usuario_id = %s", (current_user.id,))
    aluno = cur.fetchone()
    cur.close()
    conn.close()
    return aluno


def _aluno_required(f):
    """Decorator: exige role aluno/admin e aluno vinculado."""
    from functools import wraps
    @wraps(f)
    def _view(*a, **kw):
        if not (current_user.has_role("aluno") or current_user.has_role("admin")):
            flash("Acesso restrito aos alunos.", "danger")
            return redirect(url_for("painel.home"))
        aluno = _get_aluno()
        if not aluno:
            flash("Nenhum aluno está vinculado a este usuário.", "warning")
            return redirect(url_for("painel.home"))
        return f(*a, aluno=aluno, **kw)
    return _view


def _enriquecer_aluno_painel(aluno):
    """Adiciona academia_nome, turma_nome, modalidades, faixa, proxima_faixa ao aluno."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Inicializar valores padrão
        aluno.setdefault("academia_nome", None)
        aluno.setdefault("turma_nome", None)
        aluno.setdefault("faixa_nome", None)
        aluno.setdefault("graduacao_nome", None)
        
        cur.execute(
            """SELECT ac.nome AS academia_nome, t.Nome AS turma_nome
               FROM alunos a
               LEFT JOIN academias ac ON ac.id = a.id_academia
               LEFT JOIN turmas t ON t.TurmaID = a.TurmaID
               WHERE a.id = %s""",
            (aluno["id"],),
        )
        row = cur.fetchone()
        if row:
            aluno["academia_nome"] = row.get("academia_nome")
            aluno["turma_nome"] = row.get("turma_nome")
        
        # Se não encontrou turma no JOIN, tentar buscar diretamente pelo TurmaID
        if not aluno.get("turma_nome") and aluno.get("TurmaID"):
            cur.execute("SELECT Nome FROM turmas WHERE TurmaID = %s", (aluno.get("TurmaID"),))
            turma_row = cur.fetchone()
            if turma_row:
                aluno["turma_nome"] = turma_row.get("Nome")
        
        # Se ainda não encontrou, tentar buscar via aluno_turmas
        if not aluno.get("turma_nome"):
            cur.execute(
                """SELECT t.Nome FROM aluno_turmas at
                   INNER JOIN turmas t ON t.TurmaID = at.TurmaID
                   WHERE at.aluno_id = %s
                   ORDER BY at.TurmaID LIMIT 1""",
                (aluno["id"],),
            )
            turma_row = cur.fetchone()
            if turma_row:
                aluno["turma_nome"] = turma_row.get("Nome")
        
        cur.execute("SELECT faixa, graduacao FROM graduacao WHERE id = %s", (aluno.get("graduacao_id"),))
        g = cur.fetchone()
        if g:
            aluno["faixa_nome"] = g.get("faixa")
            aluno["graduacao_nome"] = g.get("graduacao")
        cur.execute(
            """SELECT m.nome FROM modalidade m
               INNER JOIN aluno_modalidades am ON am.modalidade_id = m.id
               WHERE am.aluno_id = %s ORDER BY m.nome""",
            (aluno["id"],),
        )
        modalidades_list = [r["nome"] for r in cur.fetchall()]
        aluno["modalidades"] = modalidades_list
        aluno["modalidades_nomes"] = ", ".join(modalidades_list) if modalidades_list else "-"
        # Próxima faixa dentro da MESMA modalidade, e a faixa de cada modalidade
        # do aluno (judô e jiu-jitsu separados).
        from utils import graduacao_modalidade as grad_mod
        aluno["proxima_faixa"] = grad_mod.proxima_faixa(cur, aluno.get("graduacao_id"))
        aluno["faixas_modalidade"] = [
            dict(f, proxima=grad_mod.proxima_faixa(cur, f["graduacao_id"]))
            for f in grad_mod.faixas_por_modalidade(cur, [aluno["id"]]).get(aluno["id"], [])
        ]
    except Exception:
        pass
    finally:
        cur.close()
        conn.close()


def _enviar_push_aniversariantes_hoje(anivs_hoje: list, hoje) -> None:
    """Envia push ao usuário logado sobre aniversariantes do dia (uma vez por dia)."""
    if not anivs_hoje:
        return
    chave = f"push_aniv_{hoje.isoformat()}"
    if session.get(chave):
        return
    session[chave] = True
    try:
        from utils.push_notifications import enviar_push_usuario
        nomes = ", ".join(a["nome"].split()[0] for a in anivs_hoje[:3])
        sufixo = f" +{len(anivs_hoje)-3}" if len(anivs_hoje) > 3 else ""
        enviar_push_usuario(
            current_user.id,
            title="🎂 Aniversariantes hoje!",
            body=f"{nomes}{sufixo} fazem aniversário hoje. Envie uma mensagem!",
            url="/aluno/",
            tag="aniversario",
            require_interaction=True,
        )
    except Exception:
        pass


@bp_painel_aluno.route("/")
@login_required
@_aluno_required
def painel(aluno):
    session["modo_painel"] = "aluno"
    stats = _stats_painel_aluno(aluno)
    from utils.aniversariantes import aniversariantes_do_mes_aluno_associacao
    from datetime import date
    hoje = date.today()
    anivs = aniversariantes_do_mes_aluno_associacao(current_user.id, mes=hoje.month) or []
    anivs_hoje = [a for a in anivs if a["data_nascimento"] and
                  a["data_nascimento"].day == hoje.day]
    _enviar_push_aniversariantes_hoje(anivs_hoje, hoje)
    return render_template(
        "painel/painel_aluno.html",
        usuario=current_user,
        aluno=aluno,
        stats=stats,
        aniversariantes=anivs,
        aniversariantes_hoje=anivs_hoje,
        hoje_dia=hoje.day,
        hoje_mes=hoje.month,
        hoje_ano=hoje.year,
    )


@bp_painel_aluno.route("/meu-perfil")
@login_required
@_aluno_required
def meu_perfil(aluno):
    session["modo_painel"] = "aluno"
    _enriquecer_aluno_painel(aluno)
    from blueprints.aluno.alunos import enriquecer_aluno_para_modal
    enriquecer_aluno_para_modal(aluno)
    from utils.aniversariantes import aniversariantes_do_mes_aluno_associacao
    from datetime import date
    hoje = date.today()
    anivs = aniversariantes_do_mes_aluno_associacao(current_user.id, mes=hoje.month) or []
    anivs_hoje = [a for a in anivs if a["data_nascimento"] and
                  a["data_nascimento"].day == hoje.day]
    _enviar_push_aniversariantes_hoje(anivs_hoje, hoje)
    return render_template(
        "painel_aluno/meu_perfil.html",
        usuario=current_user,
        aluno=aluno,
        aniversariantes=anivs,
        aniversariantes_hoje=anivs_hoje,
        hoje_dia=hoje.day,
        hoje_mes=hoje.month,
        hoje_ano=hoje.year,
    )


# Colunas que a tela de completar cadastro pode gravar. Lista fechada de
# propósito: o formulário é do próprio aluno, então nada além disto entra no
# UPDATE, mesmo que apareça no POST.
_COLUNAS_COMPLETAR = {
    "nome", "data_nascimento", "sexo", "cpf", "nacionalidade", "nome_mae",
    "nome_pai", "email", "tel_celular", "cep", "rua", "numero", "complemento",
    "bairro", "cidade", "estado", "peso",
    "responsavel_financeiro_nome", "responsavel_financeiro_cpf",
    "responsavel_financeiro_telefone",
}


def _so_digitos(valor):
    return "".join(c for c in str(valor or "") if c.isdigit())


def alunos_com_cadastro_pendente(usuario_id):
    """Alunos ligados a este login que ainda têm dado obrigatório em falta.

    Cobre os dois vínculos: o aluno que entra com o próprio CPF
    (`alunos.usuario_id`) e o responsável, cujo login responde por um ou mais
    alunos (`responsavel_alunos`). É pelo segundo que passa o pré-cadastro
    promovido com o CPF do responsável financeiro — o caso mais comum em
    criança, e justamente o que ficaria de fora se olhássemos só o primeiro.
    """
    from blueprints.aluno.alunos import campos_pendentes_autopreenchiveis

    if not usuario_id:
        return []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT * FROM alunos
               WHERE usuario_id = %s
                  OR id IN (SELECT aluno_id FROM responsavel_alunos WHERE usuario_id = %s)
               ORDER BY nome""",
            (usuario_id, usuario_id),
        )
        alunos = cur.fetchall() or []
    except Exception:
        alunos = []
    finally:
        cur.close()
        conn.close()
    return [a for a in alunos if campos_pendentes_autopreenchiveis(a)]


def _destino_pos_completar():
    """Painel de volta, conforme o modo em que a pessoa entrou."""
    if session.get("modo_painel") == "responsavel":
        return url_for("painel_responsavel.painel")
    return url_for("painel_aluno.meu_perfil")


@bp_painel_aluno.route("/completar-cadastro", methods=["GET", "POST"])
@login_required
def completar_cadastro():
    """Completa o cadastro no primeiro acesso do aluno ou do responsável.

    A promoção do pré-cadastro deixava o gestor na ficha para preencher o que
    faltava — trabalho de digitação que a própria família faz melhor, porque os
    dados são dela. Aqui isso acontece no primeiro login; a academia continua
    dona de turma, graduação e vínculo.
    """
    from blueprints.aluno.alunos import campos_pendentes_autopreenchiveis

    faltantes = alunos_com_cadastro_pendente(current_user.id)
    if not faltantes:
        # Sem nada pendente (ou quem abriu a URL sem ter aluno ligado): o hub
        # de modos resolve para onde essa pessoa deve ir.
        return redirect(url_for("painel.home"))

    # Todos os alunos pendentes na mesma tela. Antes era um por vez: o
    # responsável salvava um filho e caía de novo no formulário para o
    # seguinte, sem nunca ver quanto ainda faltava.
    blocos = [{"aluno": a, "pendentes": campos_pendentes_autopreenchiveis(a)}
              for a in faltantes]

    def _campo(aluno_id, coluna):
        """Nome do campo no formulário — prefixado, senão dois alunos colidem."""
        return f"a{aluno_id}_{coluna}"

    if request.method == "POST":
        por_aluno = {}
        vazios = []
        for bloco in blocos:
            aluno = bloco["aluno"]
            valores = {}
            for _campo_nome, rotulo, coluna in bloco["pendentes"]:
                if coluna not in _COLUNAS_COMPLETAR:
                    continue
                bruto = (request.form.get(_campo(aluno["id"], coluna)) or "").strip()
                if coluna in ("cpf", "responsavel_financeiro_cpf"):
                    bruto = _so_digitos(bruto)
                if coluna == "peso":
                    bruto = bruto.replace(",", ".")
                    try:
                        bruto = str(round(float(bruto), 2)) if bruto else ""
                    except ValueError:
                        bruto = ""
                if coluna == "estado":
                    bruto = bruto.upper()[:2]
                if not bruto:
                    vazios.append(f"{aluno.get('nome')}: {rotulo}"
                                  if len(blocos) > 1 else rotulo)
                    continue
                valores[coluna] = bruto
            if valores:
                por_aluno[aluno["id"]] = valores

        if vazios:
            flash("Ainda falta preencher: " + ", ".join(vazios) + ".", "danger")
            return render_template(
                "painel_aluno/completar_cadastro.html",
                blocos=blocos, form=request.form, campo=_campo,
            )

        conn = get_db_connection()
        cur = conn.cursor()
        try:
            # Uma transação para todos: metade salva seria pior do que nada,
            # porque a tela voltaria pedindo campos que a pessoa já digitou.
            for aluno_id, valores in por_aluno.items():
                sets = ", ".join(f"{c}=%s" for c in valores)
                cur.execute(
                    f"UPDATE alunos SET {sets} WHERE id=%s",
                    tuple(valores.values()) + (aluno_id,),
                )
            conn.commit()
        except Exception as e:
            conn.rollback()
            current_app.logger.error(
                f"Completar cadastro (usuário {current_user.id}): {e}", exc_info=True)
            flash("Não foi possível salvar agora. Tente novamente.", "danger")
            return redirect(url_for("painel_aluno.completar_cadastro"))
        finally:
            cur.close()
            conn.close()

        flash("Cadastro completo, obrigado! Bom treino.", "success")
        return redirect(_destino_pos_completar())

    return render_template(
        "painel_aluno/completar_cadastro.html",
        blocos=blocos, form={}, campo=_campo,
    )


def _ranking_frequencia_turmas_do_aluno(aluno):
    """Turmas do aluno com pódio de frequência (mês/ano)."""
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        ids = set()
        if aluno.get("TurmaID"):
            ids.add(aluno["TurmaID"])
        cur.execute("SELECT TurmaID FROM aluno_turmas WHERE aluno_id = %s", (aluno["id"],))
        for r in cur.fetchall():
            if r.get("TurmaID"):
                ids.add(r["TurmaID"])
        if not ids:
            cur.close()
            conn.close()
            return []
        ph = ",".join(["%s"] * len(ids))
        cur.execute(
            f"SELECT TurmaID, Nome FROM turmas WHERE TurmaID IN ({ph}) ORDER BY Nome",
            tuple(ids),
        )
        turmas_info = cur.fetchall()
        from utils.ranking_frequencia import ranking_frequencia_por_turmas

        out = ranking_frequencia_por_turmas(cur, turmas_info)
        cur.close()
        conn.close()
        return out
    except Exception:
        return []


def _stats_painel_aluno(aluno):
    """Retorna estatísticas básicas para o dashboard do aluno."""
    stats = {"mensalidades_pendentes": 0, "presencas_mes": 0, "turmas_count": 0}
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        hoje = datetime.today()
        cur.execute(
            """SELECT COUNT(*) as c FROM mensalidade_aluno ma
               JOIN mensalidades m ON m.id = ma.mensalidade_id
               WHERE ma.aluno_id = %s AND (ma.status = 'pendente' OR ma.status IS NULL)
               AND ma.data_vencimento < %s""",
            (aluno["id"], hoje.strftime("%Y-%m-%d")),
        )
        stats["mensalidades_pendentes"] = cur.fetchone().get("c") or 0
        cur.execute(
            """SELECT COUNT(*) as c FROM presencas
               WHERE aluno_id = %s AND presente = 1
               AND MONTH(data_presenca) = %s AND YEAR(data_presenca) = %s""",
            (aluno["id"], hoje.month, hoje.year),
        )
        stats["presencas_mes"] = cur.fetchone().get("c") or 0
        cur.execute(
            """SELECT COUNT(DISTINCT TurmaID) as c FROM aluno_turmas WHERE aluno_id = %s""",
            (aluno["id"],),
        )
        r = cur.fetchone()
        if r and (r.get("c") or 0) > 0:
            stats["turmas_count"] = r.get("c") or 0
        else:
            cur.execute("SELECT 1 FROM alunos WHERE id = %s AND TurmaID IS NOT NULL", (aluno["id"],))
            stats["turmas_count"] = 1 if cur.fetchone() else 0
        cur.close()
        conn.close()
    except Exception:
        pass
    return stats


def _aluno_ou_professor_required(f):
    """Permite aluno (com aluno vinculado) ou professor."""
    from functools import wraps
    @wraps(f)
    def _view(*a, **kw):
        if not (current_user.has_role("aluno") or current_user.has_role("professor") or current_user.has_role("admin")):
            flash("Acesso restrito.", "danger")
            return redirect(url_for("painel.home"))
        aluno = _get_aluno() if current_user.has_role("aluno") else None
        if current_user.has_role("aluno") and not aluno and not current_user.has_role("admin"):
            flash("Nenhum aluno vinculado a este usuário.", "warning")
            return redirect(url_for("painel.home"))
        return f(*a, aluno=aluno, **kw)
    return _view


def _buscar_alunos_turma(cur, turma_id, id_academia_turma):
    """Retorna lista de alunos da turma (mesma turma e mesma academia)."""
    try:
        if id_academia_turma is not None:
            cur.execute(f"""
                SELECT a.id, a.nome, a.foto, g.faixa AS faixa_nome, g.graduacao AS graduacao_nome
                FROM alunos a
                {_join_faixa()}
                WHERE a.TurmaID = %s AND a.id_academia = %s
                ORDER BY a.nome
            """, (turma_id, id_academia_turma))
        else:
            cur.execute(f"""
                SELECT a.id, a.nome, a.foto, g.faixa AS faixa_nome, g.graduacao AS graduacao_nome
                FROM alunos a
                {_join_faixa()}
                WHERE a.TurmaID = %s
                ORDER BY a.nome
            """, (turma_id,))
        return cur.fetchall()
    except Exception:
        return []


@bp_painel_aluno.route("/turma")
@login_required
@_aluno_ou_professor_required
def minha_turma(aluno=None):
    turma_selecionada_id = request.args.get("turma_id", type=int)
    turmas_com_alunos = []  # [(turma, alunos), ...]

    if aluno:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        turmas_list = _turmas_do_aluno(cur, aluno["id"], aluno.get("TurmaID"))
        turma_ids = [t["TurmaID"] for t in turmas_list]
        cur.close()
        conn.close()
    elif current_user.has_role("professor") or current_user.has_role("admin"):
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        turma_ids = []
        try:
            cur.execute("SELECT id FROM professores WHERE email = %s LIMIT 1", (current_user.email,))
            prof = cur.fetchone()
            if prof:
                cur.execute("SELECT TurmaID FROM turma_professor WHERE professor_id = %s ORDER BY TurmaID", (prof["id"],))
                turma_ids = [r["TurmaID"] for r in cur.fetchall()]
        except Exception:
            pass
        cur.close()
        conn.close()
    else:
        turma_ids = []

    if turma_ids:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        for tid in turma_ids:
            cur.execute("SELECT * FROM turmas WHERE TurmaID = %s", (tid,))
            t = cur.fetchone()
            if t:
                try:
                    cur.execute(
                        """SELECT p.nome FROM turma_professor tp
                           JOIN professores p ON p.id = tp.professor_id
                           WHERE tp.TurmaID = %s AND tp.tipo = 'responsavel' LIMIT 1""",
                        (tid,),
                    )
                    row = cur.fetchone()
                    t["Professor"] = row["nome"] if row and row.get("nome") else t.get("Professor") or "—"
                except Exception:
                    t["Professor"] = t.get("Professor") or "—"
                id_acad = t.get("id_academia")
                alns = _buscar_alunos_turma(cur, tid, id_acad)
                turmas_com_alunos.append((t, alns))
        cur.close()
        conn.close()

    if turma_selecionada_id and len(turmas_com_alunos) > 1:
        turmas_com_alunos.sort(key=lambda x: (0 if x[0]["TurmaID"] == turma_selecionada_id else 1, x[0]["Nome"] or ""))
    else:
        turmas_com_alunos.sort(key=lambda x: (x[0]["Nome"] or "").lower())

    return render_template(
        "painel_aluno/minha_turma.html",
        usuario=current_user,
        aluno=aluno,
        turmas_com_alunos=turmas_com_alunos,
        turma_selecionada_id=turma_selecionada_id,
    )


def _turmas_do_aluno(cur, aluno_id, aluno_turma_id):
    """Retorna lista de turmas do aluno: de aluno_turmas ou fallback para TurmaID."""
    turmas_list = []
    try:
        cur.execute("""
            SELECT t.TurmaID, t.Nome
            FROM aluno_turmas at
            JOIN turmas t ON t.TurmaID = at.TurmaID
            WHERE at.aluno_id = %s
            ORDER BY t.Nome
        """, (aluno_id,))
        turmas_list = cur.fetchall()
    except Exception:
        pass
    if not turmas_list and aluno_turma_id:
        try:
            cur.execute("SELECT TurmaID, Nome FROM turmas WHERE TurmaID = %s", (aluno_turma_id,))
            row = cur.fetchone()
            if row:
                turmas_list = [row]
        except Exception:
            pass
    return turmas_list


def _calcular_meses_filtro(ano, mes_de, mes_ate, atalho):
    """Calcula lista de meses. Retorna [] para ano inteiro."""
    hoje = datetime.today()
    a = ano or hoje.year
    if atalho == "este_mes" and a == hoje.year:
        return [hoje.month]
    if atalho == "ultimos_3" and a == hoje.year:
        m = hoje.month
        return list(range(max(1, m - 2), m + 1))
    if atalho == "trimestre" and a == hoje.year:
        m = hoje.month
        inicio = ((m - 1) // 3) * 3 + 1
        return list(range(inicio, min(inicio + 3, 13)))
    if atalho == "ano" or (not mes_de and not mes_ate and not atalho):
        return []
    if mes_de and mes_ate:
        de, ate = int(mes_de), int(mes_ate)
        if 1 <= de <= 12 and 1 <= ate <= 12:
            return list(range(min(de, ate), max(de, ate) + 1))
    if mes_de:
        m = int(mes_de)
        return [m] if 1 <= m <= 12 else []
    return []


@bp_painel_aluno.route("/presencas")
@login_required
@_aluno_required
def minhas_presencas(aluno):
    ano = request.args.get("ano", datetime.today().year, type=int)
    mes_de = request.args.get("mes_de", type=int)
    mes_ate = request.args.get("mes_ate", type=int)
    atalho = request.args.get("atalho", "").strip()
    meses_legado = [int(x) for x in request.args.getlist("mes") if str(x).isdigit() and 1 <= int(x) <= 12]
    turma_filtro_id = request.args.get("turma_id", type=int)

    meses_sel = _calcular_meses_filtro(ano, mes_de, mes_ate, atalho) if atalho or mes_de or mes_ate else meses_legado

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        _garantir_tabela_presencas_observacao_aluno(cur)
        conn.commit()
    except Exception:
        conn.rollback()

    turmas_do_aluno = _turmas_do_aluno(cur, aluno["id"], aluno.get("TurmaID"))

    if turmas_do_aluno and not turma_filtro_id:
        turma_filtro_id = turmas_do_aluno[0]["TurmaID"]

    where_extra = ""
    params_extra = []
    if turma_filtro_id:
        where_extra = " AND p.turma_id = %s"
        params_extra = [turma_filtro_id]

    try:
        join_aula = """
            LEFT JOIN registros_aula_presenca r
              ON r.turma_id = p.turma_id
             AND r.data_aula = p.data_presenca
             AND r.horario_aula = COALESCE(p.horario_aula, '00:00:00')
            LEFT JOIN presencas_observacao_aluno po
              ON po.aluno_id = p.aluno_id
             AND po.turma_id = p.turma_id
             AND po.data_aula = p.data_presenca
             AND po.horario_aula = COALESCE(p.horario_aula, '00:00:00')
        """
        sel_aula = """
                , p.horario_aula,
                 r.observacao AS aula_observacao,
                 r.plano_aula_texto AS aula_plano_texto,
                 r.plano_aula_arquivo AS aula_plano_arquivo,
                 r.plano_aula_arquivo_original AS aula_plano_arquivo_original,
                 po.observacao AS mensagem_professor_para_aluno
        """
        if meses_sel:
            placeholders = ",".join(["%s"] * len(meses_sel))
            cur.execute(
                """
                SELECT p.data_presenca, p.presente
                """
                + sel_aula
                + """
                FROM presencas p
                """
                + join_aula
                + """
                WHERE p.aluno_id = %s AND YEAR(p.data_presenca) = %s
                  AND MONTH(p.data_presenca) IN ("""
                + placeholders
                + ")"
                + where_extra
                + """
                ORDER BY p.data_presenca, p.horario_aula
            """,
                [aluno["id"], ano] + meses_sel + params_extra,
            )
        else:
            cur.execute(
                """
                SELECT p.data_presenca, p.presente
                """
                + sel_aula
                + """
                FROM presencas p
                """
                + join_aula
                + """
                WHERE p.aluno_id = %s AND YEAR(p.data_presenca) = %s
                """
                + where_extra
                + """
                ORDER BY p.data_presenca, p.horario_aula
            """,
                [aluno["id"], ano] + params_extra,
            )
        presencas = cur.fetchall()
        for pr in presencas:
            hv = pr.get("horario_aula")
            if hv is None:
                pr["horario_exibir"] = None
            elif hasattr(hv, "total_seconds"):
                sec = int(hv.total_seconds()) % 86400
                hs = f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}"
                pr["horario_exibir"] = None if hs == "00:00" else hs
            else:
                hs = hv.strftime("%H:%M") if hasattr(hv, "strftime") else str(hv)[:8]
                if len(hs) >= 5:
                    hs = hs[:5]
                pr["horario_exibir"] = None if hs in ("00:00", "00:00:00") else hs
    except Exception:
        presencas = []
    cur.close()
    conn.close()

    total = len(presencas)
    presentes = sum(1 for p in presencas if p.get("presente") == 1)
    return render_template(
        "painel_aluno/minhas_presencas.html",
        usuario=current_user,
        aluno=aluno,
        presencas=presencas,
        ano=ano,
        ano_atual=datetime.today().year,
        meses_sel=meses_sel,
        mes_de=mes_de,
        mes_ate=mes_ate,
        atalho=atalho,
        total=total,
        presentes=presentes,
        turmas_do_aluno=turmas_do_aluno,
        turma_filtro_id=turma_filtro_id,
    )


# ======================================================
# ASSOCIAÇÃO — Academias vinculadas à associação do aluno
# ======================================================


# ======================================================
# MEU CURRÍCULO — Dados do atleta (layout CV / PDF)
# ======================================================


# Rotas de painel_associacao.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de painel.py.
from .painel_associacao import (  # noqa: E402,F401
    associacao, solicitacoes_academia, solicitar_visita,
)


# Rotas de painel_mensalidades.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de painel.py.
from .painel_mensalidades import (  # noqa: E402,F401
    _calcular_valor_com_juros_multas, _status_efetivo_painel, anexar_pix_academia,
    minhas_mensalidades, pagar_cobranca_familia, pagar_mensalidade,
)


# Rotas de painel_curriculo.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de painel.py.
from .painel_curriculo import (  # noqa: E402,F401
    _build_endereco_completo, _calcular_graduacao_prevista, _formatar_carencia, curriculo,
    curriculo_impressao, simular_categorias, simular_graduacao_prevista,
)
