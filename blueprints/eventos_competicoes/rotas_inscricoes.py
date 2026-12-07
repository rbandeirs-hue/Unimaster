"""Inscrições nos eventos: inscrever, editar, cancelar, incluir avulso e consolidar.
Mesmo blueprint dos eventos."""
import json
from datetime import date
from flask import render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from utils.formularios_campos import get_label

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _academia_anchor_inscricao_avulsa, _agrupar_inscricoes_por_academia_categoria,
    _as_texto_mysql, _back_por_tipo_e_modo, _campos_form_efetivos_para_inscricoes,
    _categoria_aprox_para_atleta, _evento_encerrado, _faltando_na_inscricao,
    _fetch_inscricoes_consolidar_associacao, _get_ids_academias, _graduacoes_do_evento,
    _ids_academias_aderentes_evento, _inserir_inscricao_avulso_simples,
    _marcar_exames_faixa, _merge_campos_form_faltantes_padrao_avulso,
    _parse_data_nascimento_avulso, _pode_operar_inscricoes, _sexo_mfo_para_aprox,
    _valor_do_cadastro_aluno, bp_eventos_competicoes,
)


@bp_eventos_competicoes.route("/<int:evento_id>/gestor-incluir-participante", methods=["GET", "POST"])
@login_required
def gestor_incluir_participante_avulso(evento_id):
    """
    Inclui participante digitando os dados (mesmos campos do link público).

    Serve para atleta que NÃO está cadastrado no sistema. Disponível para a
    associação e também para a academia, que precisa inscrever gente de fora
    sem antes criar um cadastro completo de aluno.
    """
    modo = session.get("modo_painel")
    eh_associacao = modo == "associacao" and (
        current_user.has_role("gestor_associacao") or current_user.has_role("admin"))
    eh_academia = modo == "academia" and (
        current_user.has_role("gestor_academia") or current_user.has_role("admin")
        or current_user.has_role("professor"))
    if not (eh_associacao or eh_academia):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc and eh_academia:
        # A academia herda a associação do evento a que ela aderiu.
        _c = get_db_connection()
        _k = _c.cursor(dictionary=True)
        try:
            _k.execute("SELECT id_associacao FROM eventos_competicoes WHERE id = %s", (evento_id,))
            id_assoc = (_k.fetchone() or {}).get("id_associacao")
        finally:
            _k.close()
            _c.close()
    if not id_assoc:
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        try:
            cur.execute(
                """
                SELECT id, nome, data_fim, tipo, inscricao_modo, categorias_modo
                FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
                """,
                (evento_id, id_assoc),
            )
        except Exception:
            cur.execute(
                "SELECT id, nome, data_fim, tipo, inscricao_modo FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
                (evento_id, id_assoc),
            )
        ev = cur.fetchone()
        if not ev or ev.get("tipo") != "competicao":
            flash("Competição não encontrada.", "danger")
            return redirect(url_for("eventos_competicoes.lista_competicoes"))
        if "categorias_modo" not in ev:
            ev["categorias_modo"] = "padrao"
        ev["categorias_modo"] = _as_texto_mysql(ev.get("categorias_modo")) or "padrao"
        modo = ev.get("inscricao_modo") or "academias_formulario"
        if modo not in ("publico_avulso", "misto"):
            flash("Inclua participantes por aqui apenas se a competição estiver em modo avulso ou misto.", "warning")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))
        if _evento_encerrado(ev):
            flash("Prazo encerrado.", "warning")
            return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))

        academia_id = _academia_anchor_inscricao_avulsa(cur, evento_id)
        if not academia_id:
            flash("Cadastre academias na associação para usar inscrições avulsas.", "danger")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))

        categorias_opts = []
        if ev["categorias_modo"] != "aproximacao":
            cur.execute(
                """
                SELECT id, nome_categoria FROM categorias WHERE ativo = 1
                ORDER BY genero, id_classe, peso_min LIMIT 500
                """
            )
            categorias_opts = cur.fetchall()

        if request.method == "POST":
            nome = request.form.get("nome_completo", "").strip()
            data_nasc = _parse_data_nascimento_avulso(request.form.get("data_nascimento"))
            peso_raw = request.form.get("peso", "").strip().replace(",", ".")
            try:
                peso_val = float(peso_raw) if peso_raw else None
            except ValueError:
                peso_val = None
            professor = request.form.get("professor", "").strip()
            local_treino = request.form.get("local_treino", "").strip()
            categoria = (request.form.get("categoria") or "").strip()
            categoria_aprox_id = None
            if not nome:
                flash("Informe o nome completo.", "danger")
            elif not data_nasc:
                flash("Data de nascimento inválida.", "danger")
            elif peso_val is None:
                flash("Informe o peso.", "danger")
            else:
                sexo_aluno_ins = (request.form.get("sexo") or "").strip().upper()[:1]
                if sexo_aluno_ins not in ("M", "F", "O"):
                    flash("Informe o sexo (M, F ou O).", "danger")
                else:
                    if ev["categorias_modo"] == "aproximacao":
                        cn, ci = _categoria_aprox_para_atleta(
                            cur,
                            evento_id,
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
                        evento_id,
                        academia_id,
                        nome,
                        data_nasc,
                        peso_val,
                        professor,
                        local_treino,
                        categoria,
                        "manual_gestor",
                        categoria_aprox_id=categoria_aprox_id if ev["categorias_modo"] == "aproximacao" else None,
                        sexo_aluno=sexo_aluno_ins,
                    )
                    conn.commit()
                    flash("Participante incluído.", "success")
                    if ev["categorias_modo"] == "aproximacao" and not categoria_aprox_id:
                        flash(
                            "Sem faixa compatível no momento: inscrição ficou sem categoria. "
                            "Cadastre as faixas e use «Recalcular categorias».",
                            "info",
                        )
                    _emb_gestor = (request.form.get("embed") or request.args.get("embed") or "").strip().lower() in (
                        "1",
                        "true",
                        "yes",
                    )
                    if _emb_gestor:
                        return render_template(
                            "eventos_competicoes/inscricao_sucesso_recarrega.html",
                            evento_id=evento_id,
                        )
                    return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))

        return render_template(
            "eventos_competicoes/gestor_incluir_participante_avulso.html",
            evento=ev,
            categorias_opts=categorias_opts,
            back_url=url_for("eventos_competicoes.consolidar", evento_id=evento_id),
        )
    finally:
        cur.close()
        conn.close()


def _redirect_apos_falha_edicao_inscricao(evento_id, academia_id, origem):
    if origem == "consolidar":
        return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))
    if academia_id:
        return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))
    return redirect(url_for("eventos_competicoes.lista"))


def _professor_e_local_da_academia(cur, academia_id, aluno_id=None):
    """
    {professor, local_treino} da academia onde a inscrição foi feita.

    O professor vem da turma que o aluno faz nessa academia; sem turma com
    professor, cai no professor responsável da academia.
    """
    if not academia_id:
        return {"professor": "", "local_treino": ""}

    cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
    linha = cur.fetchone()
    local = (linha or {}).get("nome") or ""

    professor = ""
    if aluno_id:
        cur.execute(
            """SELECT p.nome FROM aluno_turmas at
               JOIN turmas t ON t.TurmaID = at.TurmaID AND t.id_academia = %s
               JOIN turma_professor tp ON tp.TurmaID = t.TurmaID
               JOIN professores p ON p.id = tp.professor_id
               WHERE at.aluno_id = %s LIMIT 1""",
            (academia_id, aluno_id))
        achado = cur.fetchone()
        professor = (achado or {}).get("nome") or ""
    if not professor:
        cur.execute(
            """SELECT nome FROM professores
               WHERE id_academia = %s AND (ativo = 1 OR ativo IS NULL)
               ORDER BY id LIMIT 1""", (academia_id,))
        achado = cur.fetchone()
        professor = (achado or {}).get("nome") or ""
    return {"professor": professor, "local_treino": local}


@bp_eventos_competicoes.route("/<int:evento_id>/editar-inscricao/<int:inscricao_id>", methods=["GET", "POST"])
@login_required
def editar_inscricao(evento_id, inscricao_id):
    """Gestor academia edita antes de enviar; gestor associação/admin também podem ajustar inscrições já enviadas (ex.: pela consolidação)."""
    academia_id = request.args.get("academia_id", type=int) or request.form.get("academia_id", type=int)
    origem = (request.args.get("origem") or request.form.get("origem") or "").strip()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        id_assoc_sess = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
        gestor_assoc_panel = session.get("modo_painel") == "associacao" and (
            current_user.has_role("gestor_associacao") or current_user.has_role("admin")
        )
        if not academia_id and gestor_assoc_panel and id_assoc_sess:
            cur.execute(
                """
                SELECT i.academia_id
                FROM eventos_competicoes_inscricoes i
                INNER JOIN eventos_competicoes ec ON ec.id = i.evento_id
                WHERE i.id = %s AND i.evento_id = %s AND ec.id_associacao = %s
                LIMIT 1
                """,
                (inscricao_id, evento_id, id_assoc_sess),
            )
            rw = cur.fetchone()
            if rw and rw.get("academia_id") is not None:
                academia_id = int(rw["academia_id"])

        if not academia_id:
            flash("Academia não informada.", "danger")
            return _redirect_apos_falha_edicao_inscricao(evento_id, None, origem)

        # Vale para todos os papéis (antes só gestor/professor no modo academia
        # eram conferidos): um gestor de outra associação editava inscrições de
        # academias que não são dele.
        if not _pode_operar_inscricoes(cur, evento_id, academia_id):
            flash("Acesso negado.", "danger")
            return _redirect_apos_falha_edicao_inscricao(evento_id, None, origem)

        # Verificar inscricao
        cur.execute(
            """
            SELECT i.id, i.aluno_id, i.dados_form, i.status, a.nome as aluno_nome
            FROM eventos_competicoes_inscricoes i
            LEFT JOIN alunos a ON a.id = i.aluno_id
            WHERE i.id = %s AND i.evento_id = %s AND i.academia_id = %s
            """,
            (inscricao_id, evento_id, academia_id),
        )
        inscricao = cur.fetchone()
        if not inscricao:
            flash("Inscrição não encontrada.", "danger")
            return _redirect_apos_falha_edicao_inscricao(evento_id, academia_id, origem)

        if session.get("modo_painel") == "academia" and (
            current_user.has_role("gestor_academia") or current_user.has_role("professor")
        ):
            permitidas = _get_ids_academias(cur)
            if permitidas and int(academia_id) not in permitidas:
                flash("Acesso negado.", "danger")
                return _redirect_apos_falha_edicao_inscricao(evento_id, None, origem)

        # Verificar permissão: gestor_academia, gestor_associacao ou admin podem editar
        pode_editar = (
            current_user.has_role("gestor_academia")
            or current_user.has_role("gestor_associacao")
            or current_user.has_role("admin")
        )
        if not pode_editar:
            flash("Você não tem permissão para editar inscrições.", "danger")
            return _redirect_apos_falha_edicao_inscricao(evento_id, academia_id, origem)

        pode_editar_enviada = gestor_assoc_panel and (
            current_user.has_role("gestor_associacao") or current_user.has_role("admin")
        )
        if inscricao["status"] == "enviada" and not pode_editar_enviada:
            flash("Não é possível editar inscrição já enviada.", "warning")
            return _redirect_apos_falha_edicao_inscricao(evento_id, academia_id, origem)

        try:
            cur.execute(
                "SELECT id, nome, id_formulario, data_fim, categorias_modo FROM eventos_competicoes WHERE id = %s",
                (evento_id,),
            )
        except Exception:
            cur.execute(
                "SELECT id, nome, id_formulario, data_fim FROM eventos_competicoes WHERE id = %s",
                (evento_id,),
            )
        ev = cur.fetchone()
        if not ev or _evento_encerrado(ev):
            flash("Evento encerrado.", "warning")
            return _redirect_apos_falha_edicao_inscricao(evento_id, academia_id, origem)
        if "categorias_modo" not in ev:
            ev["categorias_modo"] = "padrao"
        cat_modo_ed = _as_texto_mysql(ev.get("categorias_modo")) or "padrao"
        ev["categorias_modo"] = cat_modo_ed

        if origem == "consolidar":
            back_url = url_for("eventos_competicoes.consolidar", evento_id=evento_id)
        else:
            back_url = url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id)

        cur.execute("SELECT campo_chave, label, obrigatorio, ordem FROM formularios_campos WHERE formulario_id = %s ORDER BY ordem",
            (ev["id_formulario"] or 0,))
        campos_form = cur.fetchall()
        
        # Verificar se o formulário tem peso e data_nascimento mas não tem categoria
        # Se sim, adicionar categoria automaticamente
        campos_chaves = [c["campo_chave"] for c in campos_form]
        tem_peso = "peso" in campos_chaves
        tem_data_nasc = "data_nascimento" in campos_chaves
        tem_categoria = "categoria" in campos_chaves
        
        if cat_modo_ed != "aproximacao" and tem_peso and tem_data_nasc and not tem_categoria:
            try:
                # Adicionar categoria após peso
                ordem_peso = next((c["ordem"] for c in campos_form if c["campo_chave"] == "peso"), len(campos_form))
                from utils.formularios_campos import get_label
                label_categoria = get_label("categoria")
                cur.execute("""
                    INSERT INTO formularios_campos (formulario_id, campo_chave, label, ordem)
                    VALUES (%s, %s, %s, %s)
                """, (ev["id_formulario"], "categoria", label_categoria, ordem_peso + 1))
                conn.commit()
                # Recarregar campos
                cur.execute("SELECT campo_chave, label, obrigatorio, ordem FROM formularios_campos WHERE formulario_id = %s ORDER BY ordem",
                    (ev["id_formulario"] or 0,))
                campos_form = cur.fetchall()
            except Exception:
                # Se já existe ou erro, continuar normalmente
                pass

        if not campos_form:
            campos_form = _campos_form_efetivos_para_inscricoes(
                cur, ev.get("id_formulario"), [inscricao]
            )
        else:
            campos_form = _merge_campos_form_faltantes_padrao_avulso(campos_form)

        campos_form_ed = [
            c
            for c in campos_form
            if not (cat_modo_ed == "aproximacao" and c.get("campo_chave") == "categoria")
        ]

        cur.execute("""SELECT g.id, g.faixa, g.graduacao, g.categoria, g.modalidade_id, COALESCE(md.nome, 'Outras') AS modalidade
               FROM graduacao g LEFT JOIN modalidade md ON md.id = g.modalidade_id
               ORDER BY COALESCE(md.nome, 'Outras'), COALESCE(g.ordem, 0), g.id""")  # agrupadas por modalidade: judô e jiu-jitsu não se misturam
        graduacoes = cur.fetchall()
        cur.execute("SELECT TurmaID, Nome, Classificacao, DiasHorario FROM turmas WHERE id_academia = %s ORDER BY Nome", (academia_id,))
        turmas = cur.fetchall()
        
        # Buscar aluno para obter dados necessários para categorias
        aluno_edit = None
        if inscricao.get("aluno_id"):
            cur.execute("SELECT * FROM alunos WHERE id = %s", (inscricao["aluno_id"],))
            aluno_edit = cur.fetchone()
        graduacoes = _graduacoes_do_evento(cur, evento_id, graduacoes, aluno_edit)
        
        # Buscar categorias disponíveis
        categorias_disponiveis = []
        if cat_modo_ed != "aproximacao" and aluno_edit:
            peso = request.form.get("campo_peso") or aluno_edit.get("peso")
            data_nascimento = request.form.get("campo_data_nascimento") or aluno_edit.get("data_nascimento")
            genero = request.form.get("campo_sexo") or aluno_edit.get("sexo")
            
            if peso and data_nascimento and genero:
                try:
                    from datetime import datetime as dt
                    if isinstance(data_nascimento, str):
                        nasc = dt.strptime(data_nascimento[:10], "%Y-%m-%d").date()
                    else:
                        nasc = data_nascimento
                    hoje = date.today()
                    idade_ano_civil = hoje.year - nasc.year
                    genero_upper = (genero or "").upper()
                    peso_float = float(peso)
                    
                    if genero_upper in ("M", "F") and peso_float > 0:
                        cur.execute("""
                            SELECT id, categoria, nome_categoria, peso_min, peso_max, idade_min, idade_max
                            FROM categorias
                            WHERE genero = %s
                            AND (idade_min IS NULL OR %s >= idade_min)
                            AND (idade_max IS NULL OR %s <= idade_max)
                            AND (peso_min IS NULL OR %s >= peso_min)
                            AND (peso_max IS NULL OR %s <= peso_max)
                            ORDER BY nome_categoria
                        """, (genero_upper, idade_ano_civil, idade_ano_civil, peso_float, peso_float))
                        categorias_disponiveis = cur.fetchall()
                except Exception:
                    categorias_disponiveis = []

        skip_success_flash = False
        if request.method == "POST":
            dados = {}
            for c in campos_form_ed:
                chave = c["campo_chave"]
                val = request.form.get(f"campo_{chave}", "")
                if isinstance(val, str):
                    val = val.strip()
                # Converter data de formato BR para ISO se necessário
                if chave in ("data_nascimento", "ultimo_exame_faixa", "rg_data_emissao", "data_cadastro_zempo") and val:
                    try:
                        from datetime import datetime as dt
                        val_str = val[:10].strip()
                        if val_str and '/' in val_str:
                            partes = val_str.split('/')
                            if len(partes) == 3:
                                val = f"{partes[2]}-{partes[1]}-{partes[0]}"
                    except Exception:
                        pass
                dados[chave] = val

            def _editar_inscricao_rerender_form():
                vi = {}
                for c in campos_form_ed:
                    ch = c["campo_chave"]
                    vv = request.form.get(f"campo_{ch}", "")
                    if isinstance(vv, str):
                        vv = vv.strip()
                    vi[ch] = vv
                an = None
                if academia_id:
                    cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
                    r = cur.fetchone()
                    an = r["nome"] if r else None
                return render_template(
                    "eventos_competicoes/editar_inscricao.html",
                    evento=ev,
                    inscricao=inscricao,
                    academia_id=academia_id,
                    academia_nome=an,
                    campos_form=campos_form_ed,
                    valores_iniciais=vi,
                    graduacoes=graduacoes,
                    turmas=turmas,
                    categorias_disponiveis=[],
                    aluno=aluno_edit,
                    back_url=back_url,
                    origem=origem,
                )

            if cat_modo_ed == "aproximacao":
                try:
                    peso_ed = float(str(dados.get("peso") or "").replace(",", "."))
                except (ValueError, TypeError):
                    peso_ed = None
                sx = _sexo_mfo_para_aprox(dados.get("sexo"))
                if sx:
                    dados["sexo"] = sx
                data_iso_aprox = _parse_data_nascimento_avulso(dados.get("data_nascimento"))
                if data_iso_aprox:
                    dados["data_nascimento"] = data_iso_aprox
                dn = (str(data_iso_aprox or "")).strip()
                if not dn or sx not in ("M", "F", "O") or peso_ed is None or peso_ed <= 0:
                    flash(
                        "No modo categorias por aproximação, data de nascimento, sexo e peso são obrigatórios "
                        "e o peso deve ser maior que zero.",
                        "danger",
                    )
                    return _editar_inscricao_rerender_form()
                cur.execute(
                    "SELECT COUNT(*) AS n FROM eventos_competicoes_categorias_aprox WHERE evento_id = %s",
                    (evento_id,),
                )
                n_faixas_aprox = int((cur.fetchone() or {}).get("n") or 0)
                cn, ci = _categoria_aprox_para_atleta(
                    cur,
                    evento_id,
                    data_iso_aprox,
                    sx,
                    peso_ed,
                )
                if not cn:
                    dados.pop("categoria", None)
                    dados.pop("categoria_aprox_id", None)
                    skip_success_flash = True
                    if n_faixas_aprox == 0:
                        flash(
                            "Dados da inscrição foram salvos. Não há faixas de aproximação cadastradas neste evento — "
                            "cadastre-as em «Categorias por aproximação» para atribuir categoria automaticamente.",
                            "warning",
                        )
                    else:
                        flash(
                            "Dados da inscrição foram salvos. Nenhuma faixa cadastrada combina com ano de nascimento, "
                            "sexo e peso informados. Para atletas com sexo «Outro», inclua faixa com gênero «Ambos». "
                            "Ajuste faixas ou dados e use «Recalcular categorias» no evento se precisar.",
                            "warning",
                        )
                else:
                    dados["categoria"] = cn
                    if ci:
                        dados["categoria_aprox_id"] = int(ci)
            cur.execute("""
                UPDATE eventos_competicoes_inscricoes SET dados_form = %s WHERE id = %s
            """, (json.dumps(dados, ensure_ascii=False), inscricao_id))
            conn.commit()
            if not skip_success_flash:
                flash("Inscrição atualizada.", "success")
            if origem == "consolidar":
                return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))
            return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))

        # GET: montar valores iniciais
        valores_iniciais = {}
        dados_atuais = {}
        if inscricao.get("dados_form"):
            if isinstance(inscricao["dados_form"], str):
                try:
                    dados_atuais = json.loads(inscricao["dados_form"])
                except Exception:
                    pass
            else:
                dados_atuais = inscricao["dados_form"]
        for c in campos_form_ed:
            chave = c["campo_chave"]
            v = dados_atuais.get(chave, "")
            # O que não foi capturado na inscrição vem do cadastro do aluno, em vez
            # de aparecer em branco para ser redigitado.
            if (v is None or v == "") and aluno_edit:
                v = _valor_do_cadastro_aluno(aluno_edit, chave)
            # Professor e local de treino saem da academia onde a inscrição foi feita.
            if (v is None or v == "") and chave in ("professor", "local_treino"):
                v = _professor_e_local_da_academia(
                    cur, academia_id, inscricao.get("aluno_id")).get(chave, "")
            # Converter datas para formato BR
            if chave in ("data_nascimento", "ultimo_exame_faixa", "rg_data_emissao", "data_cadastro_zempo") and v:
                try:
                    from datetime import datetime as dt
                    # Tentar converter de ISO para BR
                    if isinstance(v, str) and '-' in v:
                        d = dt.strptime(v[:10], "%Y-%m-%d")
                        v = d.strftime("%d/%m/%Y")
                except Exception:
                    pass
            elif chave == "id_academia":
                # Usar academia_id atual
                v = academia_id or v
            valores_iniciais[chave] = v

        # Buscar nome da academia para exibição
        academia_nome = None
        if academia_id:
            cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
            ac_row = cur.fetchone()
            academia_nome = ac_row["nome"] if ac_row else None

        return render_template(
            "eventos_competicoes/editar_inscricao.html",
            evento=ev,
            inscricao=inscricao,
            academia_id=academia_id,
            academia_nome=academia_nome,
            campos_form=campos_form_ed,
            valores_iniciais=valores_iniciais,
            graduacoes=graduacoes,
            turmas=turmas,
            categorias_disponiveis=categorias_disponiveis,
            aluno=aluno_edit,
            back_url=back_url,
            origem=origem,
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/cancelar-inscricao/<int:inscricao_id>", methods=["POST"])
@login_required
def cancelar_inscricao(evento_id, inscricao_id):
    """Gestor academia cancela inscrição antes de enviar."""
    academia_id = request.form.get("academia_id", type=int)
    if not academia_id:
        flash("Academia não informada.", "danger")
        return redirect(url_for("eventos_competicoes.lista"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if not _pode_operar_inscricoes(cur, evento_id, academia_id):
            # academia_id vem do form: impede cancelar inscrição de outra academia.
            flash("Acesso negado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        # Verificar inscricao
        cur.execute("""
            SELECT i.id, i.status FROM eventos_competicoes_inscricoes i
            WHERE i.id = %s AND i.evento_id = %s AND i.academia_id = %s
        """, (inscricao_id, evento_id, academia_id))
        inscricao = cur.fetchone()
        if not inscricao:
            flash("Inscrição não encontrada.", "danger")
            return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))

        if inscricao["status"] == "enviada":
            flash("Não é possível cancelar inscrição já enviada.", "warning")
            return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))

        cur.execute("DELETE FROM eventos_competicoes_inscricoes WHERE id = %s", (inscricao_id,))
        conn.commit()
        flash("Inscrição cancelada.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))


@bp_eventos_competicoes.route("/<int:evento_id>/excluir-inscricao-consolidar/<int:inscricao_id>", methods=["POST"])
@login_required
def excluir_inscricao_consolidar(evento_id, inscricao_id):
    """Gestor da associação (ou admin) exclui inscrição a partir do consolidar."""
    if session.get("modo_painel") != "associacao" or not (
        current_user.has_role("gestor_associacao") or current_user.has_role("admin")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        return redirect(url_for("associacao.gerenciamento_associacao"))

    agr = (request.form.get("agrupamento") or "academia").strip()
    if agr not in ("academia", "categoria"):
        agr = "academia"
    redir = lambda: redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id, agrupamento=agr))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT i.id
            FROM eventos_competicoes_inscricoes i
            INNER JOIN eventos_competicoes ec ON ec.id = i.evento_id
            INNER JOIN academias ac ON ac.id = i.academia_id
            WHERE i.id = %s AND i.evento_id = %s AND ec.id_associacao = %s AND ac.id_associacao = %s
            """,
            (inscricao_id, evento_id, id_assoc, id_assoc),
        )
        if not cur.fetchone():
            flash("Inscrição não encontrada ou sem permissão.", "danger")
            return redir()
        cur.execute("DELETE FROM eventos_competicoes_inscricoes WHERE id = %s", (inscricao_id,))
        conn.commit()
        flash("Inscrição excluída.", "success")
    except Exception:
        conn.rollback()
        current_app.logger.exception(
            "excluir_inscricao_consolidar evento_id=%s inscricao_id=%s", evento_id, inscricao_id
        )
        flash("Não foi possível excluir a inscrição.", "danger")
    finally:
        cur.close()
        conn.close()
    return redir()


@bp_eventos_competicoes.route("/<int:evento_id>/incluir-avulso", methods=["GET", "POST"])
@login_required
def incluir_avulso(evento_id):
    """Gestor academia inclui aluno avulso (manual)."""
    academia_id = request.args.get("academia_id", type=int) or request.form.get("academia_id", type=int)
    if not academia_id:
        flash("Academia não informada.", "danger")
        return redirect(url_for("eventos_competicoes.lista"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # academia_id vem da URL/form: sem isso, qualquer logado listava os
        # alunos de outra academia e inscrevia atletas em nome dela.
        if not _pode_operar_inscricoes(cur, evento_id, academia_id):
            flash("Acesso negado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        cur.execute("""
            SELECT ec.id, ec.nome, ec.data_fim, ec.id_formulario, ec.tipo
            FROM eventos_competicoes ec
            INNER JOIN eventos_competicoes_adesao ea ON ea.evento_id = ec.id AND ea.academia_id = %s AND ea.aderiu = 1
            WHERE ec.id = %s
        """, (academia_id, evento_id))
        ev = cur.fetchone()
        if not ev or _evento_encerrado(ev):
            flash("Evento não encontrado ou encerrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))

        # Só os alunos que têm ESTA academia como PRINCIPAL entram na inscrição do
        # evento. Quem é vinculado secundário se inscreve pela academia principal
        # dele — evita o mesmo atleta inscrito por duas academias.
        cur.execute("SELECT a.id, a.nome FROM alunos a WHERE a.id_academia = %s ORDER BY a.nome",
                    (academia_id,))
        alunos = cur.fetchall()

        # Campos do formulário do evento, para permitir inscrever quem não tem cadastro.
        cur.execute(
            "SELECT campo_chave, label, obrigatorio, ordem FROM formularios_campos "
            "WHERE formulario_id = %s ORDER BY ordem", (ev.get("id_formulario") or 0,))
        campos_form = _merge_campos_form_faltantes_padrao_avulso(cur.fetchall())
        cur.execute("""SELECT g.id, g.faixa, g.graduacao, g.categoria, g.modalidade_id, COALESCE(md.nome, 'Outras') AS modalidade
               FROM graduacao g LEFT JOIN modalidade md ON md.id = g.modalidade_id
               ORDER BY COALESCE(md.nome, 'Outras'), COALESCE(g.ordem, 0), g.id""")  # agrupadas por modalidade: judô e jiu-jitsu não se misturam
        graduacoes = cur.fetchall()
        graduacoes = _graduacoes_do_evento(cur, evento_id, graduacoes)

        if request.method == "POST":
            aluno_id = request.form.get("aluno_id", type=int)
            if aluno_id:
                cur.execute("SELECT 1 FROM eventos_competicoes_inscricoes WHERE evento_id=%s AND academia_id=%s AND aluno_id=%s",
                    (evento_id, academia_id, aluno_id))
                if cur.fetchone():
                    flash("Aluno já inscrito.", "warning")
                else:
                    cur.execute("""
                        INSERT INTO eventos_competicoes_inscricoes (evento_id, academia_id, aluno_id, usuario_inscricao_id, inclusao_avulsa, status)
                        VALUES (%s, %s, %s, %s, 1, 'confirmada')
                    """, (evento_id, academia_id, aluno_id, current_user.id))
                    conn.commit()
                    flash("Aluno incluído.", "success")
            else:
                # Atleta sem cadastro no sistema: os dados digitados viram a
                # inscrição, sem criar um aluno.
                dados = {}
                for c in campos_form:
                    chave = c["campo_chave"]
                    valor = (request.form.get(f"campo_{chave}") or "").strip()
                    if chave in ("data_nascimento", "ultimo_exame_faixa", "rg_data_emissao") and valor and "/" in valor:
                        partes = valor[:10].split("/")
                        if len(partes) == 3:
                            valor = f"{partes[2]}-{partes[1]}-{partes[0]}"
                    dados[chave] = valor
                dados.setdefault("id_academia", str(academia_id))

                if not (dados.get("nome") or "").strip():
                    flash("Informe ao menos o nome do atleta.", "warning")
                else:
                    cur.execute(
                        """INSERT INTO eventos_competicoes_inscricoes
                           (evento_id, academia_id, aluno_id, usuario_inscricao_id,
                            dados_form, inclusao_avulsa, status)
                           VALUES (%s, %s, NULL, %s, %s, 1, 'confirmada')""",
                        (evento_id, academia_id, current_user.id, json.dumps(dados, ensure_ascii=False)))
                    conn.commit()
                    flash(f"{dados['nome']} inscrito(a).", "success")
            return redirect(url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))

        # O shell usa `academia`/`academias` na lateral e no seletor do topo.
        cur.execute("SELECT id, nome FROM academias WHERE id = %s", (academia_id,))
        academia = cur.fetchone()
        ids_acad = _get_ids_academias(cur)
        academias = []
        if ids_acad:
            cur.execute("SELECT id, nome FROM academias WHERE id IN (%s) ORDER BY nome"
                        % ",".join(["%s"] * len(ids_acad)), tuple(ids_acad))
            academias = cur.fetchall()

        return render_template("eventos_competicoes/incluir_avulso.html",
            evento=ev, alunos=alunos, academia_id=academia_id, campos_form=campos_form,
            graduacoes=graduacoes, academia=academia, academias=academias,
            back_url=url_for("eventos_competicoes.inscritos", evento_id=evento_id, academia_id=academia_id))
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/inscrever", methods=["GET", "POST"])
@login_required
def inscrever(evento_id):
    """Aluno ou responsável realiza inscrição preenchendo o formulário."""
    academia_id = request.args.get("academia_id", type=int) or request.form.get("academia_id", type=int)
    aluno_id = request.args.get("aluno_id", type=int) or request.form.get("aluno_id", type=int)
    # Exame de faixa tem inscrição própria: a promoção vem da faixa do aluno.
    _c = get_db_connection()
    _k = _c.cursor(dictionary=True)
    try:
        if _marcar_exames_faixa(_k, [{"id": evento_id}])[0].get("exame_faixa"):
            return redirect(url_for("exame_faixa.inscrever", evento_id=evento_id,
                                    **({"aluno_id": aluno_id} if aluno_id else {})))
    finally:
        _k.close()
        _c.close()
    if not academia_id:
        flash("Academia não informada.", "danger")
        return redirect(url_for("painel.home"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        try:
            cur.execute(
                """
                SELECT ec.id, ec.nome, ec.data_fim, ec.id_formulario, ec.categorias_modo
                FROM eventos_competicoes ec
                INNER JOIN eventos_competicoes_adesao ea ON ea.evento_id = ec.id AND ea.academia_id = %s AND ea.aderiu = 1
                WHERE ec.id = %s
                """,
                (academia_id, evento_id),
            )
        except Exception:
            cur.execute(
                """
                SELECT ec.id, ec.nome, ec.data_fim, ec.id_formulario
                FROM eventos_competicoes ec
                INNER JOIN eventos_competicoes_adesao ea ON ea.evento_id = ec.id AND ea.academia_id = %s AND ea.aderiu = 1
                WHERE ec.id = %s
                """,
                (academia_id, evento_id),
            )
        ev = cur.fetchone()
        if not ev:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("painel.home"))
        if "categorias_modo" not in ev:
            ev["categorias_modo"] = "padrao"
        cat_modo_insc = _as_texto_mysql(ev.get("categorias_modo")) or "padrao"
        ev["categorias_modo"] = cat_modo_insc
        if _evento_encerrado(ev):
            flash("Inscrições encerradas.", "warning")
            return redirect(url_for("painel.home"))

        # Aluno ou responsável: verificar permissão
        alunos_permitidos = []
        if current_user.has_role("aluno"):
            # Inscrição só pela academia principal do aluno, e só do próprio
            # cadastro: sem o usuario_id, um aluno inscrevia qualquer colega
            # (aluno_id da URL) e via os dados pessoais dele no formulário.
            cur.execute("SELECT a.id FROM alunos a WHERE a.id = %s AND a.id_academia = %s"
                        " AND a.usuario_id = %s",
                        (aluno_id or 0, academia_id, current_user.id))
            if cur.fetchone():
                alunos_permitidos = [aluno_id]
        elif current_user.has_role("responsavel"):
            cur.execute("SELECT aluno_id FROM responsavel_alunos WHERE usuario_id = %s", (current_user.id,))
            ids_resp = [r["aluno_id"] for r in cur.fetchall()]
            if ids_resp:
                ph = ",".join(["%s"] * len(ids_resp))
                cur.execute(f"SELECT a.id FROM alunos a WHERE a.id IN ({ph}) AND a.id_academia = %s",
                            tuple(ids_resp) + (academia_id,))
                alunos_permitidos = [r["id"] for r in cur.fetchall()]
            else:
                alunos_permitidos = []
        else:
            flash("Acesso negado.", "danger")
            return redirect(url_for("painel.home"))

        if not alunos_permitidos:
            flash("Nenhum aluno vinculado para inscrição.", "danger")
            return redirect(url_for("painel.home"))

        # Se responsável tem vários alunos, precisa escolher
        if len(alunos_permitidos) > 1 and not aluno_id:
            cur.execute("SELECT id, nome FROM alunos WHERE id IN (%s) ORDER BY nome" % ",".join(["%s"] * len(alunos_permitidos)),
                tuple(alunos_permitidos))
            alunos_sel = cur.fetchall()
            return render_template("eventos_competicoes/escolher_aluno.html",
                evento=ev, alunos=alunos_sel, academia_id=academia_id, back_url=request.referrer or url_for("painel.home"))

        aluno_id = aluno_id or alunos_permitidos[0]

        cur.execute("SELECT * FROM alunos WHERE id = %s", (aluno_id,))
        aluno = cur.fetchone()
        if not aluno or aluno_id not in alunos_permitidos:
            flash("Aluno não encontrado.", "danger")
            return redirect(url_for("painel.home"))

        # Removida verificação de "aluno já inscrito" pois agora pode haver múltiplas inscrições (uma por categoria)

        cur.execute("SELECT campo_chave, label, obrigatorio, ordem FROM formularios_campos WHERE formulario_id = %s ORDER BY ordem",
            (ev["id_formulario"] or 0,))
        campos_form = cur.fetchall()
        if not campos_form:
            flash("Formulário sem campos configurados.", "warning")
            return redirect(request.referrer or url_for("painel.home"))
        
        # Verificar se o formulário tem peso, data_nascimento e sexo mas não tem categoria
        # Se sim, adicionar categoria automaticamente
        campos_chaves = [c["campo_chave"] for c in campos_form]
        tem_peso = "peso" in campos_chaves
        tem_data_nasc = "data_nascimento" in campos_chaves
        tem_sexo = "sexo" in campos_chaves
        tem_categoria = "categoria" in campos_chaves
        
        if cat_modo_insc != "aproximacao" and tem_peso and tem_data_nasc and tem_sexo and not tem_categoria:
            try:
                # Adicionar categoria após peso
                ordem_peso = next((c["ordem"] for c in campos_form if c["campo_chave"] == "peso"), len(campos_form))
                from utils.formularios_campos import get_label
                label_categoria = get_label("categoria")
                cur.execute("""
                    INSERT INTO formularios_campos (formulario_id, campo_chave, label, ordem)
                    VALUES (%s, %s, %s, %s)
                """, (ev["id_formulario"], "categoria", label_categoria, ordem_peso + 1))
                conn.commit()
                # Recarregar campos
                cur.execute("SELECT campo_chave, label, obrigatorio, ordem FROM formularios_campos WHERE formulario_id = %s ORDER BY ordem",
                    (ev["id_formulario"] or 0,))
                campos_form = cur.fetchall()
                # Atualizar lista de chaves
                campos_chaves = [c["campo_chave"] for c in campos_form]
                tem_categoria = "categoria" in campos_chaves
            except Exception as e:
                # Se já existe ou erro, continuar normalmente
                import traceback
                print(f"Erro ao adicionar categoria ao formulário: {e}")
                print(traceback.format_exc())
                pass

        campos_form_insc = [
            c
            for c in campos_form
            if not (cat_modo_insc == "aproximacao" and c.get("campo_chave") == "categoria")
        ]

        cur.execute("""SELECT g.id, g.faixa, g.graduacao, g.categoria, g.modalidade_id, COALESCE(md.nome, 'Outras') AS modalidade
               FROM graduacao g LEFT JOIN modalidade md ON md.id = g.modalidade_id
               ORDER BY COALESCE(md.nome, 'Outras'), COALESCE(g.ordem, 0), g.id""")  # agrupadas por modalidade: judô e jiu-jitsu não se misturam
        graduacoes = cur.fetchall()
        graduacoes = _graduacoes_do_evento(cur, evento_id, graduacoes, aluno)
        cur.execute("SELECT TurmaID, Nome, Classificacao, DiasHorario FROM turmas WHERE id_academia = %s ORDER BY Nome", (academia_id,))
        turmas = cur.fetchall()
        
        # Buscar categorias disponíveis se aluno tem peso, data_nascimento e sexo
        categorias_disponiveis = []
        if cat_modo_insc != "aproximacao" and aluno.get("peso") and aluno.get("data_nascimento") and aluno.get("sexo"):
            try:
                from datetime import datetime as dt
                nasc = dt.strptime(str(aluno["data_nascimento"])[:10], "%Y-%m-%d").date()
                hoje = date.today()
                idade_ano_civil = hoje.year - nasc.year
                genero_upper = (aluno.get("sexo") or "").upper()
                peso_float = float(aluno.get("peso") or 0)
                
                if genero_upper in ("M", "F") and peso_float > 0:
                    # Mapear M/F para MASCULINO/FEMININO
                    genero_db = "MASCULINO" if genero_upper == "M" else "FEMININO" if genero_upper == "F" else genero_upper
                    cur.execute("""
                        SELECT id, categoria, nome_categoria, peso_min, peso_max, idade_min, idade_max
                        FROM categorias
                        WHERE UPPER(genero) = UPPER(%s)
                        AND (
                            (idade_min IS NULL OR %s >= idade_min)
                            AND (idade_max IS NULL OR %s <= idade_max)
                        )
                        AND (
                            (peso_min IS NULL OR %s >= peso_min)
                            AND (peso_max IS NULL OR %s <= peso_max)
                        )
                        ORDER BY nome_categoria
                    """, (genero_db, idade_ano_civil, idade_ano_civil, peso_float, peso_float))
                    categorias_disponiveis = cur.fetchall()
            except Exception:
                categorias_disponiveis = []

        if request.method == "POST":
            categorias_selecionadas = request.form.getlist("campo_categoria[]")

            dados_base = {}
            for c in campos_form_insc:
                chave = c["campo_chave"]
                val = request.form.get(f"campo_{chave}", "")
                if isinstance(val, str):
                    val = val.strip()
                dados_base[chave] = val

            # Não deixa gravar inscrição incompleta: os campos que o formulário
            # marca como obrigatórios têm de vir preenchidos.
            obrigatorios_insc = [(c["campo_chave"], c.get("label"))
                                 for c in campos_form_insc if c.get("obrigatorio")]
            faltam_insc = _faltando_na_inscricao(dados_base, obrigatorios_insc)
            if faltam_insc:
                flash("Preencha os campos obrigatórios: " + ", ".join(faltam_insc), "danger")
                return redirect(request.url)

            inscricoes_criadas = 0
            if cat_modo_insc == "aproximacao":
                try:
                    peso_ap = float(str(dados_base.get("peso") or "").replace(",", "."))
                except (ValueError, TypeError):
                    peso_ap = None
                cn, ci = _categoria_aprox_para_atleta(
                    cur,
                    evento_id,
                    dados_base.get("data_nascimento"),
                    dados_base.get("sexo"),
                    peso_ap,
                )
                if not cn:
                    flash(
                        "Não foi possível definir a categoria automaticamente (data de nascimento, sexo e peso devem "
                        "estar de acordo com as faixas da competição). Verifique os dados ou fale com a organização.",
                        "danger",
                    )
                    valores_iniciais = {}
                    for c in campos_form_insc:
                        chave = c["campo_chave"]
                        val = request.form.get(f"campo_{chave}", "")
                        if isinstance(val, str):
                            val = val.strip()
                        valores_iniciais[chave] = val
                    academia_nome = None
                    if academia_id:
                        cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
                        ac_row = cur.fetchone()
                        academia_nome = ac_row["nome"] if ac_row else None
                    return render_template(
                        "eventos_competicoes/inscrever.html",
                        evento=ev,
                        aluno=aluno,
                        academia_id=academia_id,
                        academia_nome=academia_nome,
                        campos_form=campos_form_insc,
                        valores_iniciais=valores_iniciais,
                        graduacoes=graduacoes,
                        turmas=turmas,
                        categorias_disponiveis=[],
                        back_url=request.referrer or url_for("painel.home"),
                    )
                dados = dados_base.copy()
                dados["categoria"] = cn
                if ci:
                    dados["categoria_aprox_id"] = int(ci)
                cur.execute(
                    """
                    INSERT INTO eventos_competicoes_inscricoes (evento_id, academia_id, aluno_id, usuario_inscricao_id, dados_form, inclusao_avulsa, status)
                    VALUES (%s, %s, %s, %s, %s, 0, 'confirmada')
                    """,
                    (evento_id, academia_id, aluno_id, current_user.id, json.dumps(dados, ensure_ascii=False)),
                )
                inscricoes_criadas = 1
            elif not categorias_selecionadas:
                dados = dados_base.copy()
                cur.execute(
                    """
                    INSERT INTO eventos_competicoes_inscricoes (evento_id, academia_id, aluno_id, usuario_inscricao_id, dados_form, inclusao_avulsa, status)
                    VALUES (%s, %s, %s, %s, %s, 0, 'confirmada')
                    """,
                    (evento_id, academia_id, aluno_id, current_user.id, json.dumps(dados, ensure_ascii=False)),
                )
                inscricoes_criadas = 1
            else:
                for categoria_nome in categorias_selecionadas:
                    dados = dados_base.copy()
                    dados["categoria"] = categoria_nome
                    cur.execute(
                        """
                        INSERT INTO eventos_competicoes_inscricoes (evento_id, academia_id, aluno_id, usuario_inscricao_id, dados_form, inclusao_avulsa, status)
                        VALUES (%s, %s, %s, %s, %s, 0, 'confirmada')
                        """,
                        (evento_id, academia_id, aluno_id, current_user.id, json.dumps(dados, ensure_ascii=False)),
                    )
                    inscricoes_criadas += 1

            # Atualizar dados do aluno conforme form (mapear form -> coluna DB)
            dados = dados_base.copy()  # Usar dados_base para atualização do aluno
            MAPEAMENTO_FORM_ALUNO = {
                "nome": "nome", "sexo": "sexo", "nome_pai": "nome_pai", "nome_mae": "nome_mae",
                "peso": "peso", "cpf": "cpf", "rg": "rg", "nacionalidade": "nacionalidade",
                "orgao_emissor": "orgao_emissor", "rg_data_emissao": "rg_data_emissao",
                "cep": "cep", "endereco": "rua", "numero": "numero", "bairro": "bairro",
                "cidade": "cidade", "estado": "estado", "complemento": "complemento",
                "email": "email", "observacoes": "observacoes", "zempo": "zempo",
                "responsavel_nome": "responsavel_nome", "responsavel_parentesco": "responsavel_parentesco",
                "responsavel_grau_parentesco": "responsavel_grau_parentesco",
                "responsavel_financeiro_nome": "responsavel_financeiro_nome",
                "responsavel_financeiro_cpf": "responsavel_financeiro_cpf",
                "telefone_celular": "tel_celular", "telefone_residencial": "tel_residencial",
                "telefone_comercial": "tel_comercial", "telefone_outro": "tel_outro",
                "ultimo_exame_faixa": "ultimo_exame_faixa", "data_cadastro_zempo": "data_cadastro_zempo",
                "graduacao_id": "graduacao_id", "TurmaID": "TurmaID", "data_nascimento": "data_nascimento",
            }
            for chave, val in dados.items():
                col = MAPEAMENTO_FORM_ALUNO.get(chave)
                if not col or chave in ("id_academia", "aluno_modalidade_ids", "foto"):
                    continue
                if col in ("graduacao_id", "TurmaID"):
                    try:
                        val = int(val) if val else None
                    except (ValueError, TypeError):
                        val = None
                elif col == "peso":
                    try:
                        val = float(val) if val else None
                    except (ValueError, TypeError):
                        val = None
                elif col in ("data_nascimento", "ultimo_exame_faixa", "rg_data_emissao", "data_cadastro_zempo"):
                    try:
                        from datetime import datetime as dt
                        val_str = str(val)[:10].strip()
                        if not val_str:
                            val = None
                        else:
                            # Tentar formato BR primeiro (dd/mm/yyyy), depois ISO (yyyy-mm-dd)
                            try:
                                val = dt.strptime(val_str, "%d/%m/%Y").date()
                            except ValueError:
                                try:
                                    val = dt.strptime(val_str, "%Y-%m-%d").date()
                                except ValueError:
                                    val = None
                    except Exception:
                        val = None
                if val is not None:
                    try:
                        if col == "graduacao_id":
                            # A faixa da inscrição vai para a modalidade DELA: inscrever
                            # num campeonato de jiu-jitsu não troca a faixa de judô.
                            from utils import graduacao_modalidade as grad_mod
                            if not grad_mod.tem_coluna(cur):
                                cur.execute("UPDATE alunos SET graduacao_id = %s WHERE id = %s", (val, aluno_id))
                            else:
                                grad_mod.registrar(cur, aluno_id, val)
                            continue
                        cur.execute(f"UPDATE alunos SET `{col}` = %s WHERE id = %s", (val, aluno_id))
                    except Exception:
                        pass
            conn.commit()
            if cat_modo_insc == "aproximacao":
                flash("Inscrição realizada com sucesso! Categoria definida automaticamente.", "success")
            elif categorias_selecionadas and len(categorias_selecionadas) > 1:
                flash(f"{inscricoes_criadas} inscrições realizadas com sucesso! Uma para cada categoria selecionada.", "success")
            else:
                flash("Inscrição realizada com sucesso!", "success")
            return redirect(url_for("eventos_competicoes.disponiveis", aluno_id=aluno_id))

        # GET: montar valores iniciais do aluno (mapear col DB -> form)
        REV_MAP = {"rua": "endereco", "tel_celular": "telefone_celular", "tel_residencial": "telefone_residencial",
                   "tel_comercial": "telefone_comercial", "tel_outro": "telefone_outro", "telefone": "telefone_celular"}
        valores_iniciais = {}
        for c in campos_form_insc:
            chave = c["campo_chave"]
            v = aluno.get(chave)
            if v is None and chave in ("endereco",):
                v = aluno.get("rua")
            elif v is None and chave == "telefone_celular":
                v = aluno.get("tel_celular") or aluno.get("telefone")
            elif v is None and chave in ("telefone_residencial", "telefone_comercial", "telefone_outro"):
                v = aluno.get("tel_" + chave.split("_")[1])
            if hasattr(v, "strftime"):
                # Para input type="text" com formato BR, converter para BR
                v = v.strftime("%d/%m/%Y") if v else ""
            elif chave == "id_academia":
                # Se vier ID, usar o ID da academia atual
                v = academia_id or v
            elif chave == "graduacao_id" and v:
                # Manter ID para o value (o select já mostra o nome)
                pass
            elif chave == "TurmaID" and v:
                # Manter ID para o value (o select já mostra o nome)
                pass
            valores_iniciais[chave] = v or ""

        # Buscar nome da academia para exibição
        academia_nome = None
        if academia_id:
            cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
            ac_row = cur.fetchone()
            academia_nome = ac_row["nome"] if ac_row else None
        
        return render_template(
            "eventos_competicoes/inscrever.html",
            evento=ev,
            aluno=aluno,
            academia_id=academia_id,
            academia_nome=academia_nome,
            campos_form=campos_form_insc,
            valores_iniciais=valores_iniciais,
            graduacoes=graduacoes,
            turmas=turmas,
            categorias_disponiveis=categorias_disponiveis,
            back_url=request.referrer or url_for("painel.home"),
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/consolidar")
@login_required
def consolidar(evento_id):
    """Associação: lista academias com alunos inscritos, botão exportar PDF/Excel."""
    if session.get("modo_painel") != "associacao" or not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        try:
            cur.execute(
                """
                SELECT ec.id, ec.nome, ec.data_fim, ec.id_formulario, ec.categorias_modo, ec.tipo, ec.inscricao_modo
                FROM eventos_competicoes ec WHERE ec.id = %s AND ec.id_associacao = %s
                """,
                (evento_id, id_assoc),
            )
        except Exception:
            cur.execute(
                """
                SELECT ec.id, ec.nome, ec.data_fim, ec.id_formulario, ec.categorias_modo, ec.tipo
                FROM eventos_competicoes ec WHERE ec.id = %s AND ec.id_associacao = %s
                """,
                (evento_id, id_assoc),
            )
        ev = cur.fetchone()
        if not ev:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        if "categorias_modo" not in ev:
            ev["categorias_modo"] = "padrao"
        if "tipo" not in ev:
            ev["tipo"] = None
        if "inscricao_modo" not in ev:
            ev["inscricao_modo"] = "academias_formulario"
        else:
            ev["inscricao_modo"] = _as_texto_mysql(ev.get("inscricao_modo")) or "academias_formulario"
        ev["categorias_modo"] = _as_texto_mysql(ev.get("categorias_modo")) or "padrao"
        if ev.get("tipo") is not None:
            ev["tipo"] = _as_texto_mysql(ev.get("tipo"))

        inscricoes = _fetch_inscricoes_consolidar_associacao(cur, evento_id, id_assoc)
        academias_com_inscricoes = _agrupar_inscricoes_por_academia_categoria(inscricoes)
        try:
            aderentes_ids = _ids_academias_aderentes_evento(cur, evento_id)
        except Exception:
            aderentes_ids = set()
        for _aid, ac_data in academias_com_inscricoes.items():
            ac_data["aderiu_ao_evento"] = int(_aid) in aderentes_ids

        # Calcular totais
        for ac_id, ac_data in academias_com_inscricoes.items():
            try:
                total_por_categoria = {cat: len(alunos) for cat, alunos in ac_data.get("categorias", {}).items()}
                ac_data["total_inscritos"] = sum(total_por_categoria.values())
                ac_data["total_por_categoria"] = total_por_categoria
            except Exception as e:
                import logging
                logging.error(f"Erro ao calcular totais para academia {ac_id}: {e}")
                ac_data["total_inscritos"] = 0
                ac_data["total_por_categoria"] = {}

        campos_form = _campos_form_efetivos_para_inscricoes(cur, ev.get("id_formulario"), inscricoes)
        
        # Buscar configuração de exportação salva (se o campo existir)
        configuracao_exportacao = None
        try:
            cur.execute("SELECT configuracao_exportacao FROM eventos_competicoes WHERE id = %s", (evento_id,))
            ev_row = cur.fetchone()
            if ev_row and ev_row.get("configuracao_exportacao"):
                try:
                    config_str = ev_row["configuracao_exportacao"]
                    if isinstance(config_str, str) and config_str.strip():
                        configuracao_exportacao = json.loads(config_str)
                    elif isinstance(config_str, dict):
                        configuracao_exportacao = config_str
                except (json.JSONDecodeError, TypeError) as e:
                    # Log do erro mas continua sem configuração
                    import logging
                    logging.warning(f"Erro ao parsear configuracao_exportacao: {e}")
                    pass
        except Exception as e:
            # Campo não existe ainda ou erro na query, usar None
            import logging
            logging.warning(f"Erro ao buscar configuracao_exportacao: {e}")
            pass

        # Preparar agrupamento por categoria também
        categorias_com_inscricoes = {}
        for ac_id, ac_data in academias_com_inscricoes.items():
            for categoria, alunos in ac_data.get("categorias", {}).items():
                if categoria not in categorias_com_inscricoes:
                    categorias_com_inscricoes[categoria] = {
                        "academias": {},
                        "total_inscritos": 0
                    }
                # Agrupar alunos por academia dentro da categoria
                for aluno in alunos:
                    academia_nome = ac_data.get("academia_nome", "Academia Desconhecida")
                    if academia_nome not in categorias_com_inscricoes[categoria]["academias"]:
                        categorias_com_inscricoes[categoria]["academias"][academia_nome] = []
                    categorias_com_inscricoes[categoria]["academias"][academia_nome].append(aluno)
        
        # Calcular totais por categoria
        for categoria, cat_data in categorias_com_inscricoes.items():
            total = sum(len(alunos) for alunos in cat_data["academias"].values())
            cat_data["total_inscritos"] = total
        
        # Calcular total geral de inscritos
        total_geral_inscritos = len(inscricoes)
        
        # Buscar mapeamento de academias e graduações para exibir nomes ao invés de IDs
        academias_map = {}
        graduacoes_map = {}
        try:
            # Buscar todas as academias da associação
            cur.execute("SELECT id, nome FROM academias WHERE id_associacao = %s", (id_assoc,))
            for row in cur.fetchall():
                academias_map[str(row["id"])] = row["nome"]
            
            # Buscar todas as graduações
            cur.execute("SELECT id, faixa, graduacao, categoria FROM graduacao")
            for row in cur.fetchall():
                graduacao_nome = f"{row.get('faixa', '')} {row.get('graduacao', '')} {row.get('categoria', '')}".strip()
                graduacoes_map[str(row["id"])] = graduacao_nome if graduacao_nome else f"ID {row['id']}"
        except Exception as e:
            import logging
            logging.warning(f"Erro ao buscar mapeamentos de academias/graduações: {e}")
        
        # Obter tipo de agrupamento (padrão: academia)
        agrupamento = request.args.get("agrupamento", "academia")
        
        try:
            return render_template("eventos_competicoes/consolidar.html",
                evento=ev, academias_com_inscricoes=academias_com_inscricoes, 
                categorias_com_inscricoes=categorias_com_inscricoes,
                campos_form=campos_form, agrupamento=agrupamento,
                configuracao_exportacao=configuracao_exportacao or {},
                total_geral_inscritos=total_geral_inscritos,
                academias_map=academias_map,
                graduacoes_map=graduacoes_map,
                back_url=_back_por_tipo_e_modo(evento_id, ev.get("tipo"), cur=cur),
            )
        except Exception as e:
            import logging
            logging.error(f"Erro ao renderizar template consolidar: {e}", exc_info=True)
            flash(f"Erro ao carregar página: {str(e)}", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
    finally:
        cur.close()
        conn.close()
