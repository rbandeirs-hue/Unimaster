"""Inscrição por link: pública (token do evento) e da academia (token da adesão).
Mesmo blueprint dos eventos."""
import json
import secrets
from flask import render_template, redirect, url_for, flash, request
from flask_login import login_required
from extensions import csrf
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _academia_anchor_inscricao_avulsa, _as_texto_mysql, _categoria_aprox_para_atleta,
    _evento_encerrado, _faltando_na_inscricao, _graduacoes_do_evento,
    _ids_academias_aderentes_evento, _inserir_inscricao_avulso_simples,
    _merge_campos_form_faltantes_padrao_avulso, _modo_aceita_inscricao_publica,
    _parse_data_nascimento_avulso, _pode_operar_inscricoes,
    _professores_responsavel_por_academia_para_link, bp_eventos_competicoes,
)


def _professores_associacao_para_link(cur, id_assoc):
    cur.execute(
        """
        SELECT p.id, p.nome, p.id_academia, ac.nome AS academia_nome
        FROM professores p
        LEFT JOIN academias ac ON ac.id = p.id_academia
        WHERE p.id_associacao = %s AND p.ativo = 1 AND p.status = 'ativo'
        ORDER BY COALESCE(ac.nome, ''), p.nome
        """,
        (id_assoc,),
    )
    return cur.fetchall()


def _academias_opcoes_inscricao_publica(cur, evento_id, id_assoc):
    """Academias com adesão confirmada; se nenhuma, todas da associação (para não bloquear o formulário)."""
    cur.execute(
        """
        SELECT ac.id, ac.nome FROM academias ac
        INNER JOIN eventos_competicoes_adesao ea
          ON ea.academia_id = ac.id AND ea.evento_id = %s AND ea.aderiu = 1
        WHERE ac.id_associacao = %s
        ORDER BY ac.nome
        """,
        (evento_id, id_assoc),
    )
    rows = cur.fetchall()
    if rows:
        return rows
    cur.execute(
        "SELECT id, nome FROM academias WHERE id_associacao = %s ORDER BY nome",
        (id_assoc,),
    )
    return cur.fetchall()


def _professores_opcoes_inscricao_publica(cur, id_assoc):
    return _professores_associacao_para_link(cur, id_assoc)


def _resolver_academia_id_inscricao_publica(cur, evento_id, id_assoc, id_academia_form):
    """FK da inscrição: academia escolhida (se válida) ou âncora atual."""
    try:
        wanted = int(id_academia_form) if id_academia_form not in (None, "") else None
    except (TypeError, ValueError):
        wanted = None
    cur.execute("SELECT id FROM academias WHERE id_associacao = %s", (id_assoc,))
    permitidos = {int(r["id"]) for r in cur.fetchall()}
    if wanted is not None and wanted in permitidos:
        aderentes = _ids_academias_aderentes_evento(cur, evento_id)
        if not aderentes or wanted in aderentes:
            return wanted
    return _academia_anchor_inscricao_avulsa(cur, evento_id)


def _professor_publico_valido(cur, professor_id, id_assoc):
    if not professor_id:
        return None
    try:
        pid = int(professor_id)
    except (TypeError, ValueError):
        return None
    cur.execute(
        """
        SELECT id, nome FROM professores
        WHERE id = %s AND id_associacao = %s AND ativo = 1 AND status = 'ativo'
        LIMIT 1
        """,
        (pid, id_assoc),
    )
    return cur.fetchone()


def _evento_por_token_inscricao_publica(cur, token):
    if not token or len(str(token)) > 96:
        return None
    try:
        cur.execute(
            """
            SELECT id, nome, data_fim, tipo, id_associacao, inscricao_modo, public_inscricao_token, categorias_modo
            FROM eventos_competicoes
            WHERE public_inscricao_token = %s
            LIMIT 1
            """,
            (token,),
        )
        row = cur.fetchone()
    except Exception:
        try:
            cur.execute(
                """
                SELECT id, nome, data_fim, tipo, id_associacao, inscricao_modo, public_inscricao_token
                FROM eventos_competicoes
                WHERE public_inscricao_token = %s
                LIMIT 1
                """,
                (token,),
            )
            row = cur.fetchone()
        except Exception:
            return None
    if row and "categorias_modo" not in row:
        row["categorias_modo"] = "padrao"
    return row


@bp_eventos_competicoes.route("/inscricao-publica/<token>", methods=["GET", "POST"])
@csrf.exempt
def inscricao_publica(token):
    """Inscrição aberta por link (sem login): dados básicos para competição avulsa/mista."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        ev = _evento_por_token_inscricao_publica(cur, token)
        if not ev:
            return render_template(
                "eventos_competicoes/inscricao_publica.html",
                erro="Link inválido ou expirado.",
                evento=None,
                token=token,
            ), 404
        if ev.get("tipo") != "competicao" or not _modo_aceita_inscricao_publica(ev.get("inscricao_modo") or ""):
            return render_template(
                "eventos_competicoes/inscricao_publica.html",
                erro="Esta competição não aceita inscrição por este link.",
                evento=ev,
                token=token,
            ), 403
        if _evento_encerrado(ev):
            return render_template(
                "eventos_competicoes/inscricao_publica.html",
                erro="O prazo de inscrições desta competição já encerrou.",
                evento=ev,
                token=token,
            )

        id_assoc_ev = int(ev["id_associacao"])
        if not _academia_anchor_inscricao_avulsa(cur, ev["id"]):
            return render_template(
                "eventos_competicoes/inscricao_publica.html",
                erro="Não há academia vinculada à competição para registrar a inscrição. Cadastre academias na associação.",
                evento=ev,
                token=token,
            ), 503

        cat_modo_ev = _as_texto_mysql(ev.get("categorias_modo")) or "padrao"
        ev["categorias_modo"] = cat_modo_ev
        categorias_opts = []
        if cat_modo_ev != "aproximacao":
            cur.execute(
                """
                SELECT id, nome_categoria FROM categorias WHERE ativo = 1
                ORDER BY genero, id_classe, peso_min
                LIMIT 500
                """
            )
            categorias_opts = cur.fetchall()
        academias_opts = _academias_opcoes_inscricao_publica(cur, ev["id"], id_assoc_ev)
        professores_opts = _professores_opcoes_inscricao_publica(cur, id_assoc_ev)
        professor_pre = _professor_publico_valido(cur, request.args.get("professor_id"), id_assoc_ev)
        # Ids dos professores que são o RESPONSÁVEL de cada academia (um por academia),
        # para o formulário já vir com o responsável pré-selecionado.
        responsaveis_ids = {
            p["id"] for p in _professores_responsavel_por_academia_para_link(cur, id_assoc_ev)
        }

        def _tpl_inscricao_publica(**extra):
            kw = dict(
                evento=ev,
                token=token,
                categorias_opts=categorias_opts,
                academias_opts=academias_opts,
                professores_opts=professores_opts,
                professor_pre=professor_pre,
                responsaveis_ids=responsaveis_ids,
            )
            kw.update(extra)
            return kw

        if request.method == "POST":
            nome = request.form.get("nome_completo", "").strip()
            data_nasc = _parse_data_nascimento_avulso(request.form.get("data_nascimento"))
            peso_raw = request.form.get("peso", "").strip().replace(",", ".")
            try:
                peso_val = float(peso_raw) if peso_raw else None
            except ValueError:
                peso_val = None
            id_academia_form = request.form.get("id_academia", "").strip()
            prof_sel = request.form.get("professor_id", "").strip()
            professor_manual = request.form.get("professor", "").strip()
            local_extra = request.form.get("local_treino", "").strip()
            categoria = (request.form.get("categoria") or "").strip()
            categoria_aprox_id = None
            pid_json = None
            professor = professor_manual
            if prof_sel.isdigit():
                prow = _professor_publico_valido(cur, int(prof_sel), id_assoc_ev)
                if prow:
                    professor = prow["nome"]
                    pid_json = prow["id"]
            if not professor:
                professor = professor_manual
            id_academia_escolhida = None
            if id_academia_form.isdigit():
                id_academia_escolhida = int(id_academia_form)
            local_treino = local_extra
            if id_academia_escolhida:
                cur.execute(
                    "SELECT nome FROM academias WHERE id = %s AND id_associacao = %s LIMIT 1",
                    (id_academia_escolhida, id_assoc_ev),
                )
                an = cur.fetchone()
                if an:
                    local_treino = (an["nome"] + (f" — {local_extra}" if local_extra else "")).strip()
            academia_fk = _resolver_academia_id_inscricao_publica(cur, ev["id"], id_assoc_ev, id_academia_form or None)
            if not nome:
                flash("Informe o nome completo.", "danger")
            elif not data_nasc:
                flash("Informe a data de nascimento válida.", "danger")
            elif peso_val is None:
                flash("Informe o peso (número).", "danger")
            else:
                sexo_aluno_ins = (request.form.get("sexo") or "").strip().upper()[:1]
                if sexo_aluno_ins not in ("M", "F", "O"):
                    flash("Informe o sexo (masculino, feminino ou outro).", "danger")
                else:
                    if cat_modo_ev == "aproximacao":
                        cn, ci = _categoria_aprox_para_atleta(
                            cur,
                            ev["id"],
                            data_nasc,
                            sexo_aluno_ins,
                            peso_val,
                        )
                        if cn and ci:
                            categoria, categoria_aprox_id = cn, ci
                        else:
                            categoria = ""
                            categoria_aprox_id = None
                    _inserir_inscricao_avulso_simples(
                        cur,
                        ev["id"],
                        academia_fk,
                        nome,
                        data_nasc,
                        peso_val,
                        professor,
                        local_treino,
                        categoria,
                        "link_publico",
                        professor_id=pid_json,
                        id_academia_escolhida=id_academia_escolhida,
                        categoria_aprox_id=categoria_aprox_id,
                        sexo_aluno=sexo_aluno_ins,
                    )
                    conn.commit()
                    flash("Inscrição registrada com sucesso.", "success")
                    if cat_modo_ev == "aproximacao" and not categoria_aprox_id:
                        flash(
                            "Por enquanto não há faixa cadastrada que corresponda aos seus dados: a inscrição ficou "
                            "sem categoria. A organização poderá cadastrar as faixas e atualizar as categorias depois.",
                            "info",
                        )
                    return render_template(
                        "eventos_competicoes/inscricao_publica.html",
                        **_tpl_inscricao_publica(ok=True),
                    )

        return render_template("eventos_competicoes/inscricao_publica.html", **_tpl_inscricao_publica())
    finally:
        cur.close()
        conn.close()


def _campos_evento_para_form(cur, id_formulario):
    """Campos do formulário do evento, prontos para a tela pública."""
    cur.execute(
        "SELECT campo_chave, label, obrigatorio, ordem FROM formularios_campos "
        "WHERE formulario_id = %s ORDER BY ordem", (id_formulario or 0,))
    return _merge_campos_form_faltantes_padrao_avulso(cur.fetchall())


@bp_eventos_competicoes.route("/<int:evento_id>/locais-inscricao", methods=["POST"])
@login_required
def salvar_locais_inscricao(evento_id):
    """Academia define quais locais de treino valem para a inscrição deste evento."""
    academia_id = request.form.get("academia_id", type=int)
    if not academia_id:
        flash("Academia não informada.", "danger")
        return redirect(url_for("eventos_competicoes.lista_eventos"))

    escolhidos = {int(i) for i in request.form.getlist("local_id") if i.isdigit()}
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if not _pode_operar_inscricoes(cur, evento_id, academia_id):
            # academia_id vem do form: impede mexer nos locais de outra academia.
            flash("Acesso negado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        # Só locais da própria academia podem ser vinculados.
        cur.execute("SELECT id FROM locais_treino WHERE academia_id = %s", (academia_id,))
        validos = {r["id"] for r in cur.fetchall()}
        escolhidos &= validos

        cur.execute(
            "DELETE FROM evento_locais_treino WHERE evento_id = %s AND academia_id = %s",
            (evento_id, academia_id))
        for local_id in escolhidos:
            cur.execute(
                """INSERT INTO evento_locais_treino (evento_id, academia_id, local_treino_id)
                   VALUES (%s, %s, %s)""", (evento_id, academia_id, local_id))
        conn.commit()
        flash(f"{len(escolhidos)} local(is) vinculado(s) à inscrição deste evento.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))


@bp_eventos_competicoes.route("/<int:evento_id>/gerar-link-inscricao", methods=["POST"])
@login_required
def gerar_link_inscricao(evento_id):
    """Cria (ou reaproveita) o token do link público desta academia neste evento."""
    academia_id = request.form.get("academia_id", type=int)
    if not academia_id:
        flash("Academia não informada.", "danger")
        return redirect(url_for("eventos_competicoes.lista_eventos"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if not _pode_operar_inscricoes(cur, evento_id, academia_id):
            # academia_id vem do form: impede gerar o link público de outra academia.
            flash("Acesso negado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        cur.execute(
            "SELECT id, token_inscricao, aderiu FROM eventos_competicoes_adesao "
            "WHERE evento_id = %s AND academia_id = %s", (evento_id, academia_id))
        adesao = cur.fetchone()
        if not adesao or not adesao.get("aderiu"):
            flash("Adira ao evento antes de gerar o link de inscrição.", "warning")
        elif adesao.get("token_inscricao"):
            flash("Link de inscrição já estava gerado.", "info")
        else:
            token = "ac" + secrets.token_urlsafe(20)
            cur.execute("UPDATE eventos_competicoes_adesao SET token_inscricao = %s WHERE id = %s",
                        (token, adesao["id"]))
            conn.commit()
            flash("Link de inscrição gerado.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))


def _adesao_por_token_inscricao(cur, token):
    """(evento, academia_id) do link público, ou (None, None)."""
    cur.execute(
        """SELECT ea.academia_id, ec.id AS evento_id, ec.nome AS evento_nome,
                  ec.data_fim, ec.id_formulario, ec.categorias_modo, ec.tipo,
                  ac.nome AS academia_nome
           FROM eventos_competicoes_adesao ea
           JOIN eventos_competicoes ec ON ec.id = ea.evento_id
           JOIN academias ac ON ac.id = ea.academia_id
           WHERE ea.token_inscricao = %s AND ea.aderiu = 1""", (token,))
    linha = cur.fetchone()
    if not linha:
        return None
    return linha


@bp_eventos_competicoes.route("/inscricao/<token>", methods=["GET"])
@csrf.exempt
def inscricao_academia(token):
    """Formulário público de inscrição da academia (sem login)."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dados = _adesao_por_token_inscricao(cur, token)
        if not dados:
            return render_template("eventos_competicoes/inscricao_academia.html",
                                   invalido=True), 404
        if _evento_encerrado(dados):
            return render_template("eventos_competicoes/inscricao_academia.html",
                                   encerrado=True, evento=dados)

        campos = _campos_evento_para_form(cur, dados["id_formulario"])
        cur.execute("""SELECT g.id, g.faixa, g.graduacao, g.categoria, g.modalidade_id, COALESCE(md.nome, 'Outras') AS modalidade
               FROM graduacao g LEFT JOIN modalidade md ON md.id = g.modalidade_id
               ORDER BY COALESCE(md.nome, 'Outras'), COALESCE(g.ordem, 0), g.id""")  # agrupadas por modalidade: judô e jiu-jitsu não se misturam
        graduacoes = cur.fetchall()
        graduacoes = _graduacoes_do_evento(cur, dados.get("evento_id"), graduacoes)
        # Locais vinculados a ESTE evento. Se a academia não restringiu nenhum,
        # o formulário oferece todos os locais ativos dela — cadastrar já basta
        # para aparecer; a vinculação serve só para limitar a um subconjunto.
        cur.execute(
            """SELECT lt.id, lt.nome, p.nome AS professor_nome
               FROM evento_locais_treino elt
               JOIN locais_treino lt ON lt.id = elt.local_treino_id
               LEFT JOIN professores p ON p.id = lt.professor_id
               WHERE elt.evento_id = %s AND elt.academia_id = %s AND lt.ativo = 1
               ORDER BY lt.nome""",
            (dados["evento_id"], dados["academia_id"]))
        locais = cur.fetchall()
        if not locais:
            cur.execute(
                """SELECT lt.id, lt.nome, p.nome AS professor_nome
                   FROM locais_treino lt LEFT JOIN professores p ON p.id = lt.professor_id
                   WHERE lt.academia_id = %s AND lt.ativo = 1 ORDER BY lt.nome""",
                (dados["academia_id"],))
            locais = cur.fetchall()
    finally:
        cur.close()
        conn.close()

    return render_template("eventos_competicoes/inscricao_academia.html",
                           token=token, evento=dados, campos=campos,
                           graduacoes=graduacoes, locais=locais)


@bp_eventos_competicoes.route("/inscricao/<token>", methods=["POST"])
@csrf.exempt
def inscricao_academia_enviar(token):
    """Grava a inscrição enviada pelo formulário público da academia."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dados = _adesao_por_token_inscricao(cur, token)
        if not dados or _evento_encerrado(dados):
            flash("Este link não está mais disponível.", "danger")
            return redirect(url_for("eventos_competicoes.inscricao_academia", token=token))

        campos = _campos_evento_para_form(cur, dados["id_formulario"])
        valores = {}
        for c in campos:
            chave = c["campo_chave"]
            if chave in ("id_academia", "categoria"):
                continue
            v = (request.form.get(f"campo_{chave}") or "").strip()
            if chave in ("data_nascimento", "ultimo_exame_faixa", "rg_data_emissao") and v and "/" in v:
                p = v[:10].split("/")
                if len(p) == 3:
                    v = f"{p[2]}-{p[1]}-{p[0]}"
            valores[chave] = v
        valores["id_academia"] = str(dados["academia_id"])

        # Local de treino: grava o nome e puxa o professor do local escolhido.
        local_id = request.form.get("local_treino_id", type=int)
        if local_id:
            cur.execute(
                """SELECT lt.nome, p.nome AS professor_nome
                   FROM locais_treino lt LEFT JOIN professores p ON p.id = lt.professor_id
                   WHERE lt.id = %s AND lt.academia_id = %s""",
                (local_id, dados["academia_id"]))
            local = cur.fetchone()
            if local:
                valores["local_treino"] = local["nome"]
                if local.get("professor_nome"):
                    valores["professor"] = local["professor_nome"]

        # Sem local informado, o local de treino passa a ser a própria academia
        # que gerou o formulário — todo atleta fica com uma origem registrada.
        if not (valores.get("local_treino") or "").strip():
            valores["local_treino"] = dados["academia_nome"]

        # Valida obrigatórios do evento.
        obrigatorios = [(c["campo_chave"], c.get("label")) for c in campos if c.get("obrigatorio")]
        faltam = _faltando_na_inscricao(valores, obrigatorios)
        if not (valores.get("nome") or "").strip():
            faltam.insert(0, "Nome")
        if faltam:
            flash("Preencha os campos obrigatórios: " + ", ".join(dict.fromkeys(faltam)), "danger")
            return redirect(url_for("eventos_competicoes.inscricao_academia", token=token))

        cur.execute(
            """INSERT INTO eventos_competicoes_inscricoes
               (evento_id, academia_id, aluno_id, dados_form, inclusao_avulsa, status)
               VALUES (%s, %s, NULL, %s, 1, 'confirmada')""",
            (dados["evento_id"], dados["academia_id"],
             json.dumps(valores, ensure_ascii=False)))
        conn.commit()
    finally:
        cur.close()
        conn.close()

    return render_template("eventos_competicoes/inscricao_academia.html",
                           sucesso=True, evento=dados, token=token)
