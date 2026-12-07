"""Cadastro, edição, finalização e exclusão de eventos; painel da competição.
Mesmo blueprint dos eventos."""
import os
import secrets
from datetime import datetime, date
from flask import render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    UPLOAD_ANEXOS, _as_texto_mysql, _back_por_tipo_e_modo, _evento_tem_modalidade,
    _fetch_placar_controle_modelo_evento, _ids_academias_aderentes_evento,
    _marcar_exames_faixa, _modo_aceita_inscricao_publica,
    _normalize_placar_controle_modelo, _professores_responsavel_por_academia_para_link,
    _url_lista_eventos_competicoes, bp_eventos_competicoes,
)


def _try_update_placar_controle_modelo(cur, evento_id, id_associacao, modelo):
    m = _normalize_placar_controle_modelo(modelo)
    try:
        cur.execute(
            "UPDATE eventos_competicoes SET placar_controle_modelo = %s WHERE id = %s AND id_associacao = %s",
            (m, evento_id, id_associacao),
        )
        return True
    except Exception as ex:
        err = str(ex).lower()
        if "placar_controle_modelo" in err or "1054" in err or "unknown column" in err:
            return False
        raise


def _salvar_anexo_evento(file_storage, evento_id):
    """Salva anexo de evento em static/uploads/eventos_anexos/ — valida magic bytes."""
    from utils.upload_seguro import validar_upload, nome_seguro, UploadInvalido
    if not file_storage or not file_storage.filename:
        return None
    try:
        ext = validar_upload(
            file_storage,
            extensoes_extras={"pdf", "doc", "docx", "xls", "xlsx", "jpg", "jpeg", "png", "gif", "txt"},
        )
    except UploadInvalido:
        return None

    filename_original = secure_filename(file_storage.filename)
    filename_safe = nome_seguro(f"evento_{evento_id}", ext)
    
    folder = os.path.join(current_app.root_path, "static", "uploads", UPLOAD_ANEXOS)
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, filename_safe)
    
    try:
        file_storage.save(filepath)
        tamanho = os.path.getsize(filepath)
        return {
            "nome_original": filename_original,
            "caminho": filename_safe,
            "tamanho": tamanho,
            "tipo_mime": file_storage.content_type or "application/octet-stream"
        }
    except Exception as e:
        current_app.logger.error(f"Erro ao salvar anexo: {e}")
        return None


def _ids_academias_associacao(cursor, id_associacao):
    """Retorna ids das academias da associação."""
    cursor.execute("SELECT id FROM academias WHERE id_associacao = %s ORDER BY nome", (id_associacao,))
    return [r["id"] for r in cursor.fetchall()]


def _tipo_calendario_para_sinc(tipo_ec, natureza_ec):
    """
    Sincronização com tabela `eventos` (calendário): competição festival
    aparece como tipo 'evento', para não tratar como competição oficial.
    """
    if tipo_ec != "competicao":
        return "evento"
    n = natureza_ec or "oficial"
    if n == "festival":
        return "evento"
    return "competicao"


def _dados_exame_do_form():
    """Campos do exame de faixa vindos do formulário de evento.

    No exame, `data_inicio`/`data_fim` são a abertura e o encerramento das
    inscrições; a prova e o pagamento têm campos próprios.
    """
    def _dt(campo, fmt):
        bruto = (request.form.get(campo) or "").strip()
        if not bruto:
            return None
        try:
            return datetime.strptime(bruto[:len(datetime.now().strftime(fmt))], fmt)
        except ValueError:
            return None
    prova = _dt("exame_data_prova", "%Y-%m-%dT%H:%M")
    prazo = _dt("exame_prazo_pagamento", "%Y-%m-%d")
    return {
        "data_prova": prova,
        "prazo_pagamento": prazo.date() if prazo else None,
        "gera_fatura": bool(request.form.get("exame_gera_fatura")),
    }


def _gravar_exame_faixa(cur, evento_id, marcado, dados=None):
    """Liga/desliga o exame de faixa, grava prova/pagamento e ajusta o calendário.

    No calendário o exame aparece como tipo 'exame' no DIA DA PROVA — as datas
    do evento são o período de inscrição, que não interessa a quem olha a agenda.
    """
    dados = dados or {}
    try:
        cur.execute("UPDATE eventos_competicoes SET exame_faixa = %s WHERE id = %s",
                    (1 if marcado else 0, evento_id))
        if not marcado:
            cur.execute("UPDATE eventos SET tipo = 'evento' WHERE evento_competicao_id = %s AND tipo = 'exame'",
                        (evento_id,))
            return True
        try:
            cur.execute(
                """UPDATE eventos_competicoes
                   SET exame_data_prova = %s, exame_prazo_pagamento = %s, exame_gera_fatura = %s
                   WHERE id = %s""",
                (dados.get("data_prova"), dados.get("prazo_pagamento"),
                 1 if dados.get("gera_fatura") else 0, evento_id))
        except Exception:
            pass  # EXF-02 não aplicada: segue só com a marca
        cur.execute("UPDATE eventos SET tipo = 'exame' WHERE evento_competicao_id = %s", (evento_id,))
        # Exame de faixa abre as inscrições para todos os alunos: toda academia
        # da associação já entra aderida, sem esperar alguém clicar em "Aderir".
        cur.execute("""UPDATE eventos_competicoes_adesao SET aderiu = 1, data_adesao = COALESCE(data_adesao, NOW())
                       WHERE evento_id = %s AND aderiu = 0""", (evento_id,))
        prova = dados.get("data_prova")
        if prova:
            cur.execute(
                """UPDATE eventos SET data_inicio = %s, data_fim = %s, hora_inicio = %s, hora_fim = NULL
                   WHERE evento_competicao_id = %s""",
                (prova.date(), prova.date(), prova.time(), evento_id))
        else:
            cur.execute(
                """UPDATE eventos SET data_inicio = data_fim, hora_inicio = NULL, hora_fim = NULL
                   WHERE evento_competicao_id = %s""", (evento_id,))
        return True
    except Exception:
        return False


def _normalizar_inscricao_modo(modo_form, tipo_ec):
    if tipo_ec != "competicao":
        return "academias_formulario"
    if modo_form in ("academias_formulario", "publico_avulso", "misto"):
        return modo_form
    return "academias_formulario"


def _compute_inscricao_modo_e_token(tipo_ec, modo_form, token_atual=None, regenerar=False):
    """Calcula (modo, token) sem gravar no banco. token None = sem link público."""
    modo = _normalizar_inscricao_modo(modo_form, tipo_ec)
    token = None
    if tipo_ec == "competicao" and _modo_aceita_inscricao_publica(modo):
        raw = token_atual
        if raw is not None and not isinstance(raw, str):
            raw = str(raw)
        token = (raw or "").strip() or None
        if regenerar or not token:
            token = secrets.token_urlsafe(24)
    return modo, token


def _aplicar_modo_e_token_inscricao(cur, evento_id, tipo_ec, modo_form, token_atual=None, regenerar=False):
    """Persiste inscricao_modo e token (ou NULL). Retorna (modo, token_efetivo, sucesso_no_banco)."""
    modo, token = _compute_inscricao_modo_e_token(tipo_ec, modo_form, token_atual, regenerar)
    try:
        cur.execute(
            """
            UPDATE eventos_competicoes
            SET inscricao_modo = %s, public_inscricao_token = %s
            WHERE id = %s
            """,
            (modo, token, evento_id),
        )
        return modo, token, True
    except Exception as ex:
        current_app.logger.warning("inscricao_modo/token não gravados (migração?): %s", ex)
        return modo, token_atual, False


def _lista_academias_adesao_evento(cur, evento_id, id_assoc):
    """Academias da associação com flag de adesão ao evento."""
    cur.execute(
        """
        SELECT ac.id, ac.nome, COALESCE(ea.aderiu, 0) AS aderiu
        FROM academias ac
        LEFT JOIN eventos_competicoes_adesao ea
          ON ea.academia_id = ac.id AND ea.evento_id = %s
        WHERE ac.id_associacao = %s
        ORDER BY ac.nome
        """,
        (evento_id, id_assoc),
    )
    return cur.fetchall()


def _gravar_modalidade_evento(cur, evento_id, exame_faixa=False):
    """Modalidade do campeonato (campo `modalidade_id` do formulário).

    É ela que diz qual faixa do aluno vem na inscrição — judô e jiu-jitsu não
    se misturam. Exame de faixa é sempre judô. Sem a MM-12, não faz nada.
    """
    if not _evento_tem_modalidade(cur):
        return
    if exame_faixa:
        from utils import graduacao_modalidade as grad_mod
        mid = grad_mod.id_modalidade_judo(cur)
    elif "modalidade_id" in request.form:
        v = (request.form.get("modalidade_id") or "").strip()
        mid = int(v) if v.isdigit() else None
    else:
        return
    cur.execute("UPDATE eventos_competicoes SET modalidade_id = %s WHERE id = %s", (mid, evento_id))


@bp_eventos_competicoes.route("/cadastro", methods=["GET", "POST"])
@login_required
def cadastro():
    """Associação cria evento com formulário e data fim."""
    if session.get("modo_painel") != "associacao":
        flash("Disponível apenas em modo associação.", "danger")
        return redirect(url_for("painel.home"))
    if not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        flash("Selecione a associação.", "warning")
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, nome FROM formularios WHERE id_associacao = %s AND ativo = 1 ORDER BY nome", (id_assoc,))
        formularios = cur.fetchall()

        tipo_query = (request.args.get("tipo") or "").strip()
        if tipo_query not in ("evento", "competicao"):
            tipo_query = ""

        if request.method == "POST":
            nome = request.form.get("nome", "").strip()
            descricao = request.form.get("descricao", "").strip()
            tipo = request.form.get("tipo", "evento")
            id_formulario = request.form.get("id_formulario", type=int) or None
            data_inicio = request.form.get("data_inicio") or None
            data_fim = request.form.get("data_fim")
            if not nome or not data_fim:
                flash("Informe nome e data/hora fim do evento.", "danger")
                return render_template(
                    "eventos_competicoes/cadastro.html",
                    formularios=formularios,
                    back_url=_url_lista_eventos_competicoes(tipo if tipo in ("evento", "competicao") else None),
                    tipo_default=tipo if tipo in ("evento", "competicao") else "evento",
                    anexos_existentes=[],
                )
            if tipo not in ("evento", "competicao"):
                tipo = "evento"
            natureza = None
            categorias_modo = "padrao"
            if tipo == "competicao":
                natureza = request.form.get("natureza", "oficial") or "oficial"
                if natureza not in ("oficial", "festival"):
                    natureza = "oficial"
                categorias_modo = request.form.get("categorias_modo", "padrao") or "padrao"
                if categorias_modo not in ("padrao", "aproximacao"):
                    categorias_modo = "padrao"
            try:
                dt_fim = datetime.strptime(data_fim[:16], "%Y-%m-%dT%H:%M") if data_fim else None
            except Exception:
                dt_fim = None
            if not dt_fim:
                flash("Data/hora fim inválida.", "danger")
                return render_template(
                    "eventos_competicoes/cadastro.html",
                    formularios=formularios,
                    back_url=_url_lista_eventos_competicoes(tipo if tipo in ("evento", "competicao") else None),
                    tipo_default=tipo if tipo in ("evento", "competicao") else "evento",
                    anexos_existentes=[],
                )

            dt_ini = None
            if data_inicio:
                try:
                    dt_ini = datetime.strptime(data_inicio[:16], "%Y-%m-%dT%H:%M")
                except Exception:
                    pass

            modo_ins = request.form.get("inscricao_modo", "academias_formulario")
            modo_i, token_i = _compute_inscricao_modo_e_token(tipo, modo_ins, None, False)
            gravou_modo_no_insert = False
            try:
                cur.execute(
                    """
                    INSERT INTO eventos_competicoes (nome, descricao, id_associacao, id_formulario, tipo, natureza, categorias_modo, data_inicio, data_fim, inscricao_modo, public_inscricao_token)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        nome,
                        descricao or None,
                        id_assoc,
                        id_formulario,
                        tipo,
                        natureza,
                        categorias_modo,
                        dt_ini,
                        dt_fim,
                        modo_i,
                        token_i,
                    ),
                )
                gravou_modo_no_insert = True
            except Exception as ins_ev:
                err_ins = str(ins_ev).lower()
                falta_nc = ("unknown column" in err_ins or "1054" in err_ins) and (
                    "natureza" in err_ins or "categorias_modo" in err_ins
                )
                if falta_nc:
                    try:
                        cur.execute(
                            """
                            INSERT INTO eventos_competicoes (nome, descricao, id_associacao, id_formulario, tipo, data_inicio, data_fim, inscricao_modo, public_inscricao_token)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (nome, descricao or None, id_assoc, id_formulario, tipo, dt_ini, dt_fim, modo_i, token_i),
                        )
                        gravou_modo_no_insert = True
                    except Exception as ins2:
                        err2 = str(ins2).lower()
                        falta_ins = ("unknown column" in err2 or "1054" in err2) and (
                            "inscricao_modo" in err2 or "public_inscricao" in err2
                        )
                        if falta_ins:
                            cur.execute(
                                """
                                INSERT INTO eventos_competicoes (nome, descricao, id_associacao, id_formulario, tipo, data_inicio, data_fim)
                                VALUES (%s, %s, %s, %s, %s, %s, %s)
                                """,
                                (nome, descricao or None, id_assoc, id_formulario, tipo, dt_ini, dt_fim),
                            )
                        else:
                            raise
                elif "inscricao_modo" in err_ins or "public_inscricao" in err_ins:
                    cur.execute(
                        """
                        INSERT INTO eventos_competicoes (nome, descricao, id_associacao, id_formulario, tipo, natureza, categorias_modo, data_inicio, data_fim)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (nome, descricao or None, id_assoc, id_formulario, tipo, natureza, categorias_modo, dt_ini, dt_fim),
                    )
                else:
                    raise
            evento_id = cur.lastrowid
            if not gravou_modo_no_insert:
                _aplicar_modo_e_token_inscricao(cur, evento_id, tipo, modo_ins)
            if tipo == "competicao":
                pcm_new = _normalize_placar_controle_modelo(request.form.get("placar_controle_modelo"))
                if not _try_update_placar_controle_modelo(cur, evento_id, id_assoc, pcm_new):
                    flash(
                        "Controle do placar não gravado nesta competição. Execute no MySQL: migrations/add_placar_controle_modelo_evento.sql",
                        "warning",
                    )

            # Processar anexos enviados
            anexos_enviados = request.files.getlist("anexos")
            for anexo_file in anexos_enviados:
                if anexo_file and anexo_file.filename:
                    resultado = _salvar_anexo_evento(anexo_file, evento_id)
                    if resultado:
                        descricao_anexo = request.form.get(f"descricao_anexo_{anexo_file.filename}", "").strip() or None
                        cur.execute("""
                            INSERT INTO eventos_competicoes_anexos 
                            (evento_id, nome_arquivo, caminho_arquivo, tamanho_bytes, tipo_mime, descricao, criado_por)
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """, (
                            evento_id,
                            resultado["nome_original"],
                            resultado["caminho"],
                            resultado["tamanho"],
                            resultado["tipo_mime"],
                            descricao_anexo,
                            current_user.id
                        ))

            academias_ids = _ids_academias_associacao(cur, id_assoc)
            for ac_id in academias_ids:
                cur.execute("""
                    INSERT INTO eventos_competicoes_adesao (evento_id, academia_id, aderiu) VALUES (%s, %s, 0)
                """, (evento_id, ac_id))

            # Inserir no calendário da associação e das academias automaticamente
            dt_ini_date = dt_ini.date() if dt_ini else (dt_fim.date() if dt_fim else date.today())
            dt_fim_date = dt_fim.date() if dt_fim else dt_ini_date
            hora_ini = dt_ini.time() if dt_ini and hasattr(dt_ini, "time") else None
            hora_fim = dt_fim.time() if dt_fim and hasattr(dt_fim, "time") else None
            tipo_cal = _tipo_calendario_para_sinc(tipo, natureza)
            try:
                cur.execute("""
                    INSERT INTO eventos (titulo, descricao, data_inicio, data_fim, hora_inicio, hora_fim, tipo, recorrente,
                        nivel, nivel_id, criado_por_usuario_id, origem_sincronizacao, evento_competicao_id, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 'associacao', %s, %s, 'eventos_competicoes', %s, 'ativo')
                """, (nome, descricao or None, dt_ini_date, dt_fim_date, hora_ini, hora_fim, tipo_cal, id_assoc, current_user.id, evento_id))
                for ac_id in academias_ids:
                    cur.execute("""
                        INSERT INTO eventos (titulo, descricao, data_inicio, data_fim, hora_inicio, hora_fim, tipo, recorrente,
                            nivel, nivel_id, criado_por_usuario_id, origem_sincronizacao, evento_competicao_id, status)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 'academia', %s, %s, 'eventos_competicoes', %s, 'ativo')
                    """, (nome, descricao or None, dt_ini_date, dt_fim_date, hora_ini, hora_fim, tipo_cal, ac_id, current_user.id, evento_id))
            except Exception:
                try:
                    cur.execute("""
                        INSERT INTO eventos (titulo, descricao, data_inicio, data_fim, hora_inicio, hora_fim, tipo, recorrente,
                            nivel, nivel_id, criado_por_usuario_id, origem_sincronizacao, status)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 'associacao', %s, %s, 'eventos_competicoes', 'ativo')
                    """, (nome, descricao or None, dt_ini_date, dt_fim_date, hora_ini, hora_fim, tipo_cal, id_assoc, current_user.id))
                    for ac_id in academias_ids:
                        cur.execute("""
                            INSERT INTO eventos (titulo, descricao, data_inicio, data_fim, hora_inicio, hora_fim, tipo, recorrente,
                                nivel, nivel_id, criado_por_usuario_id, origem_sincronizacao, status)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 'academia', %s, %s, 'eventos_competicoes', 'ativo')
                        """, (nome, descricao or None, dt_ini_date, dt_fim_date, hora_ini, hora_fim, tipo_cal, ac_id, current_user.id))
                except Exception:
                    pass

            exame_faixa = tipo == "evento" and bool(request.form.get("exame_faixa"))
            if exame_faixa and not _gravar_exame_faixa(cur, evento_id, True, _dados_exame_do_form()):
                exame_faixa = False
                flash("Evento criado sem a marca de exame de faixa: rode migrations/executar_exf_01_exame_faixa.py.",
                      "warning")
            _gravar_modalidade_evento(cur, evento_id, exame_faixa=exame_faixa)
            conn.commit()
            if tipo == "competicao":
                flash("Competição criada. Use Editar para o menu completo (inscrições, chaves, placar, etc.).", "success")
            elif exame_faixa:
                flash("Exame de faixa criado e aberto para todas as academias — os alunos se inscrevem pela promoção de cada um.",
                      "success")
                return redirect(url_for("exame_faixa.exames"))
            else:
                flash("Evento criado. As academias podem aderir.", "success")
            return redirect(_url_lista_eventos_competicoes(tipo))

        # Buscar anexos existentes (vazio no cadastro)
        anexos_existentes = []

        return render_template(
            "eventos_competicoes/cadastro.html",
            formularios=formularios,
            anexos_existentes=anexos_existentes,
            back_url=_url_lista_eventos_competicoes(tipo_query or None),
            tipo_default=tipo_query or "evento",
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/painel-competicao", methods=["GET"])
@login_required
def painel_competicao(evento_id):
    """Página só com os cards de opções da competição (lista → abre esta tela)."""
    if session.get("modo_painel") != "associacao":
        flash("Disponível apenas em modo associação.", "danger")
        return redirect(url_for("painel.home"))
    if not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        flash("Selecione a associação.", "warning")
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        try:
            cur.execute(
                """
                SELECT id, nome, tipo, categorias_modo
                FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
                """,
                (evento_id, id_assoc),
            )
        except Exception as ex_pc:
            err_pc = str(ex_pc).lower()
            if "categorias_modo" in err_pc or "1054" in err_pc or "unknown column" in err_pc:
                cur.execute(
                    "SELECT id, nome, tipo FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
                    (evento_id, id_assoc),
                )
            else:
                raise
        evento = cur.fetchone()
        if not evento:
            flash("Competição não encontrada.", "danger")
            return redirect(url_for("eventos_competicoes.lista_competicoes"))
        if "categorias_modo" not in evento:
            evento["categorias_modo"] = "padrao"
        evento["tipo"] = _as_texto_mysql(evento.get("tipo")) or "evento"
        evento["categorias_modo"] = _as_texto_mysql(evento.get("categorias_modo")) or "padrao"
        if evento.get("tipo") != "competicao":
            flash("Este painel é apenas para competições de judô.", "warning")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))

        return render_template(
            "eventos_competicoes/painel_competicao.html",
            evento=evento,
            back_url=url_for("eventos_competicoes.lista_competicoes"),
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/editar/<int:evento_id>", methods=["GET", "POST"])
@login_required
def editar(evento_id):
    """Associação edita evento existente."""
    if session.get("modo_painel") != "associacao":
        flash("Disponível apenas em modo associação.", "danger")
        return redirect(url_for("painel.home"))
    if not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        flash("Selecione a associação.", "warning")
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        try:
            cur.execute("""
                SELECT id, nome, descricao, tipo, natureza, categorias_modo, id_formulario, data_inicio, data_fim,
                       inscricao_modo, public_inscricao_token
                FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
            """, (evento_id, id_assoc))
        except Exception as ex_ed:
            err_ed = str(ex_ed).lower()
            if "inscricao_modo" in err_ed or "public_inscricao" in err_ed:
                try:
                    cur.execute("""
                        SELECT id, nome, descricao, tipo, natureza, categorias_modo, id_formulario, data_inicio, data_fim
                        FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
                    """, (evento_id, id_assoc))
                except Exception as ex_ed2:
                    err_ed2s = str(ex_ed2).lower()
                    if "natureza" in err_ed2s or "categorias_modo" in err_ed2s or "1054" in err_ed2s or "unknown column" in err_ed2s:
                        cur.execute("""
                            SELECT id, nome, descricao, tipo, id_formulario, data_inicio, data_fim
                            FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
                        """, (evento_id, id_assoc))
                    else:
                        raise
            elif "natureza" in err_ed or "categorias_modo" in err_ed or "1054" in err_ed or "unknown column" in err_ed:
                cur.execute("""
                    SELECT id, nome, descricao, tipo, id_formulario, data_inicio, data_fim
                    FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
                """, (evento_id, id_assoc))
            else:
                raise
        evento = cur.fetchone()
        if not evento:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        _marcar_exames_faixa(cur, [evento])
        try:
            cur.execute("""SELECT exame_data_prova, exame_prazo_pagamento, exame_gera_fatura
                           FROM eventos_competicoes WHERE id = %s""", (evento_id,))
            evento.update(cur.fetchone() or {})
        except Exception:
            pass
        if "natureza" not in evento:
            evento["natureza"] = None
        if "categorias_modo" not in evento:
            evento["categorias_modo"] = "padrao"
        if evento.get("tipo") == "competicao" and not evento.get("natureza"):
            evento["natureza"] = "oficial"
        evento["tipo"] = _as_texto_mysql(evento.get("tipo")) or "evento"
        if evento.get("natureza") is not None:
            evento["natureza"] = _as_texto_mysql(evento.get("natureza"))
        evento["categorias_modo"] = _as_texto_mysql(evento.get("categorias_modo")) or "padrao"
        if "inscricao_modo" not in evento:
            evento["inscricao_modo"] = "academias_formulario"
        if "public_inscricao_token" not in evento:
            evento["public_inscricao_token"] = None
        evento["inscricao_modo"] = _as_texto_mysql(evento.get("inscricao_modo")) or "academias_formulario"
        if evento.get("public_inscricao_token"):
            evento["public_inscricao_token"] = _as_texto_mysql(evento.get("public_inscricao_token")) or None
        evento["placar_controle_modelo"] = _fetch_placar_controle_modelo_evento(cur, evento_id)

        lista_back = _back_por_tipo_e_modo(evento_id, evento.get("tipo"), cur=cur)

        cur.execute("SELECT id, nome FROM formularios WHERE id_associacao = %s AND ativo = 1 ORDER BY nome", (id_assoc,))
        formularios = cur.fetchall()
        
        # Buscar anexos existentes
        cur.execute("""
            SELECT id, nome_arquivo, caminho_arquivo, tamanho_bytes, tipo_mime, descricao, created_at
            FROM eventos_competicoes_anexos
            WHERE evento_id = %s
            ORDER BY created_at DESC
        """, (evento_id,))
        anexos_existentes = cur.fetchall()
        for anexo in anexos_existentes:
            # Formatar tamanho
            tamanho = anexo.get("tamanho_bytes") or 0
            if tamanho < 1024:
                anexo["tamanho_formatado"] = f"{tamanho} B"
            elif tamanho < 1024 * 1024:
                anexo["tamanho_formatado"] = f"{tamanho / 1024:.1f} KB"
            else:
                anexo["tamanho_formatado"] = f"{tamanho / (1024 * 1024):.1f} MB"

        academias_adesao = _lista_academias_adesao_evento(cur, evento_id, id_assoc)
        # Link por academia só para as que aderiram a este evento.
        aderentes = _ids_academias_aderentes_evento(cur, evento_id)
        professores_para_links = _professores_responsavel_por_academia_para_link(
            cur, id_assoc, academias_permitidas=aderentes)

        if request.method == "POST":
            nome = request.form.get("nome", "").strip()
            descricao = request.form.get("descricao", "").strip()
            tipo = request.form.get("tipo", "evento")
            id_formulario = request.form.get("id_formulario", type=int) or None
            data_inicio = request.form.get("data_inicio") or None
            data_fim = request.form.get("data_fim")
            if not nome or not data_fim:
                flash("Informe nome e data/hora fim do evento.", "danger")
                if tipo == "competicao":
                    evento["placar_controle_modelo"] = _normalize_placar_controle_modelo(
                        request.form.get("placar_controle_modelo")
                    )
                return render_template(
                    "eventos_competicoes/editar.html",
                    evento=evento,
                    formularios=formularios,
                    anexos_existentes=anexos_existentes,
                    back_url=_url_lista_eventos_competicoes(tipo if tipo in ("evento", "competicao") else evento.get("tipo")),
                    data_inicio_val=data_inicio or "",
                    data_fim_val=data_fim or "",
                    academias_adesao=academias_adesao,
                    professores_para_links=professores_para_links,
                )
            if tipo not in ("evento", "competicao"):
                tipo = "evento"
            natureza = None
            categorias_modo = "padrao"
            if tipo == "competicao":
                natureza = request.form.get("natureza", "oficial") or "oficial"
                if natureza not in ("oficial", "festival"):
                    natureza = "oficial"
                categorias_modo = request.form.get("categorias_modo", "padrao") or "padrao"
                if categorias_modo not in ("padrao", "aproximacao"):
                    categorias_modo = "padrao"
            try:
                dt_fim = datetime.strptime(data_fim[:16], "%Y-%m-%dT%H:%M") if data_fim else None
            except Exception:
                dt_fim = None
            if not dt_fim:
                flash("Data/hora fim inválida.", "danger")
                if tipo == "competicao":
                    evento["placar_controle_modelo"] = _normalize_placar_controle_modelo(
                        request.form.get("placar_controle_modelo")
                    )
                return render_template(
                    "eventos_competicoes/editar.html",
                    evento=evento,
                    formularios=formularios,
                    anexos_existentes=anexos_existentes,
                    back_url=_url_lista_eventos_competicoes(tipo if tipo in ("evento", "competicao") else evento.get("tipo")),
                    data_inicio_val=data_inicio or "",
                    data_fim_val=data_fim or "",
                    academias_adesao=academias_adesao,
                    professores_para_links=professores_para_links,
                )
            
            # Remover anexos marcados para exclusão
            anexos_remover = request.form.getlist("remover_anexo")
            for anexo_id in anexos_remover:
                try:
                    anexo_id_int = int(anexo_id)
                    # Buscar caminho do arquivo antes de deletar
                    cur.execute("SELECT caminho_arquivo FROM eventos_competicoes_anexos WHERE id = %s AND evento_id = %s", 
                               (anexo_id_int, evento_id))
                    anexo_row = cur.fetchone()
                    if anexo_row:
                        # Deletar arquivo físico
                        filepath = os.path.join(current_app.root_path, "static", "uploads", UPLOAD_ANEXOS, anexo_row["caminho_arquivo"])
                        try:
                            if os.path.exists(filepath):
                                os.remove(filepath)
                        except Exception:
                            pass
                        # Deletar registro no banco
                        cur.execute("DELETE FROM eventos_competicoes_anexos WHERE id = %s AND evento_id = %s", 
                                   (anexo_id_int, evento_id))
                except Exception:
                    pass

            dt_ini = None
            if data_inicio:
                try:
                    dt_ini = datetime.strptime(data_inicio[:16], "%Y-%m-%dT%H:%M")
                except Exception:
                    pass

            modo_ed = request.form.get("inscricao_modo", "academias_formulario")
            regenerar_link = bool(request.form.get("regenerar_link_publico"))
            modo_i, token_i = _compute_inscricao_modo_e_token(
                tipo,
                modo_ed,
                token_atual=evento.get("public_inscricao_token"),
                regenerar=regenerar_link,
            )

            def _upd_ev_cols(cols_sql, params):
                cur.execute(
                    f"""
                    UPDATE eventos_competicoes
                    SET {cols_sql}
                    WHERE id = %s AND id_associacao = %s
                    """,
                    params,
                )

            try:
                _upd_ev_cols(
                    """nome = %s, descricao = %s, tipo = %s, natureza = %s, categorias_modo = %s, id_formulario = %s, data_inicio = %s, data_fim = %s,
                        inscricao_modo = %s, public_inscricao_token = %s""",
                    (
                        nome,
                        descricao or None,
                        tipo,
                        natureza,
                        categorias_modo,
                        id_formulario,
                        dt_ini,
                        dt_fim,
                        modo_i,
                        token_i,
                        evento_id,
                        id_assoc,
                    ),
                )
            except Exception as up_ev:
                err_up = str(up_ev).lower()
                # Não usar "1054" / "unknown column" sozinhos: qualquer coluna nova (ex.: inscricao_modo)
                # cairia aqui e este UPDATE removeria natureza/categorias_modo da gravação.
                falta_natureza_ou_categorias = ("unknown column" in err_up or "1054" in err_up) and (
                    "natureza" in err_up or "categorias_modo" in err_up
                )
                if falta_natureza_ou_categorias:
                    try:
                        _upd_ev_cols(
                            """nome = %s, descricao = %s, tipo = %s, id_formulario = %s, data_inicio = %s, data_fim = %s,
                                inscricao_modo = %s, public_inscricao_token = %s""",
                            (
                                nome,
                                descricao or None,
                                tipo,
                                id_formulario,
                                dt_ini,
                                dt_fim,
                                modo_i,
                                token_i,
                                evento_id,
                                id_assoc,
                            ),
                        )
                    except Exception as up_ev2:
                        err2 = str(up_ev2).lower()
                        falta_insc_cols = ("unknown column" in err2 or "1054" in err2) and (
                            "inscricao_modo" in err2 or "public_inscricao" in err2
                        )
                        if falta_insc_cols:
                            _upd_ev_cols(
                                "nome = %s, descricao = %s, tipo = %s, id_formulario = %s, data_inicio = %s, data_fim = %s",
                                (nome, descricao or None, tipo, id_formulario, dt_ini, dt_fim, evento_id, id_assoc),
                            )
                            _m, _t, ok_extra = _aplicar_modo_e_token_inscricao(
                                cur,
                                evento_id,
                                tipo,
                                modo_ed,
                                token_atual=evento.get("public_inscricao_token"),
                                regenerar=regenerar_link,
                            )
                            if not ok_extra:
                                flash(
                                    "Modo de inscrição/link não gravado. Confirme a migração add_competicao_inscricao_modo_publica.sql no MySQL.",
                                    "warning",
                                )
                        else:
                            raise
                elif "inscricao_modo" in err_up or "public_inscricao" in err_up:
                    _upd_ev_cols(
                        "nome = %s, descricao = %s, tipo = %s, natureza = %s, categorias_modo = %s, id_formulario = %s, data_inicio = %s, data_fim = %s",
                        (
                            nome,
                            descricao or None,
                            tipo,
                            natureza,
                            categorias_modo,
                            id_formulario,
                            dt_ini,
                            dt_fim,
                            evento_id,
                            id_assoc,
                        ),
                    )
                    _m, _t, ok_extra = _aplicar_modo_e_token_inscricao(
                        cur,
                        evento_id,
                        tipo,
                        modo_ed,
                        token_atual=evento.get("public_inscricao_token"),
                        regenerar=regenerar_link,
                    )
                    if not ok_extra:
                        flash(
                            "Modo de inscrição/link não gravado. Confirme a migração add_competicao_inscricao_modo_publica.sql no MySQL.",
                            "warning",
                        )
                else:
                    raise

            if tipo == "competicao":
                pcm_ev = _normalize_placar_controle_modelo(request.form.get("placar_controle_modelo"))
                if not _try_update_placar_controle_modelo(cur, evento_id, id_assoc, pcm_ev):
                    flash(
                        "Opção de controle do placar não gravada. Execute no MySQL: migrations/add_placar_controle_modelo_evento.sql",
                        "warning",
                    )

            # Processar novos anexos enviados
            anexos_enviados = request.files.getlist("anexos")
            for anexo_file in anexos_enviados:
                if anexo_file and anexo_file.filename:
                    resultado = _salvar_anexo_evento(anexo_file, evento_id)
                    if resultado:
                        descricao_anexo = request.form.get(f"descricao_anexo_{anexo_file.filename}", "").strip() or None
                        cur.execute("""
                            INSERT INTO eventos_competicoes_anexos 
                            (evento_id, nome_arquivo, caminho_arquivo, tamanho_bytes, tipo_mime, descricao, criado_por)
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """, (
                            evento_id,
                            resultado["nome_original"],
                            resultado["caminho"],
                            resultado["tamanho"],
                            resultado["tipo_mime"],
                            descricao_anexo,
                            current_user.id
                        ))

            # Atualizar eventos do calendário vinculados
            dt_ini_date = dt_ini.date() if dt_ini else (dt_fim.date() if dt_fim else date.today())
            dt_fim_date = dt_fim.date() if dt_fim else dt_ini_date
            hora_ini = dt_ini.time() if dt_ini and hasattr(dt_ini, "time") else None
            hora_fim = dt_fim.time() if dt_fim and hasattr(dt_fim, "time") else None
            tipo_cal = _tipo_calendario_para_sinc(tipo, natureza)
            try:
                cur.execute("""
                    UPDATE eventos
                    SET titulo = %s, descricao = %s, data_inicio = %s, data_fim = %s, hora_inicio = %s, hora_fim = %s, tipo = %s
                    WHERE evento_competicao_id = %s
                """, (nome, descricao or None, dt_ini_date, dt_fim_date, hora_ini, hora_fim, tipo_cal, evento_id))
            except Exception:
                pass

            marcadas = set(request.form.getlist("adesao_academia"))
            cur.execute("SELECT id FROM academias WHERE id_associacao = %s", (id_assoc,))
            for row_ac in cur.fetchall():
                ac_id = int(row_ac["id"])
                ader = 1 if str(ac_id) in marcadas else 0
                cur.execute(
                    """
                    INSERT INTO eventos_competicoes_adesao (evento_id, academia_id, aderiu)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE aderiu = VALUES(aderiu)
                    """,
                    (evento_id, ac_id, ader),
                )

            # Só mexe na marca quando o formulário trouxe o campo (tela de evento).
            if tipo == "evento" and request.form.get("exame_faixa_presente"):
                _gravar_exame_faixa(cur, evento_id, bool(request.form.get("exame_faixa")),
                                    _dados_exame_do_form())
            _gravar_modalidade_evento(cur, evento_id)
            conn.commit()
            if tipo == "competicao":
                flash("Competição atualizada. O menu acima reúne inscrições, chaves, placar e demais opções.", "success")
            else:
                flash("Evento atualizado.", "success")
            _ed_q = {}
            if (request.args.get("embed") or "").strip().lower() in ("1", "true", "yes"):
                _ed_q["embed"] = 1
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id, **_ed_q))

        # GET: formatar datas para datetime-local
        data_inicio_val = ""
        data_fim_val = ""
        if evento.get("data_inicio"):
            di = evento["data_inicio"]
            if hasattr(di, "strftime"):
                data_inicio_val = di.strftime("%Y-%m-%dT%H:%M")
            else:
                data_inicio_val = str(di)[:16].replace(" ", "T")
        if evento.get("data_fim"):
            df = evento["data_fim"]
            if hasattr(df, "strftime"):
                data_fim_val = df.strftime("%Y-%m-%dT%H:%M")
            else:
                data_fim_val = str(df)[:16].replace(" ", "T")

        return render_template(
            "eventos_competicoes/editar.html",
            evento=evento,
            formularios=formularios,
            data_inicio_val=data_inicio_val,
            data_fim_val=data_fim_val,
            anexos_existentes=anexos_existentes,
            back_url=lista_back,
            academias_adesao=academias_adesao,
            professores_para_links=professores_para_links,
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/finalizar/<int:evento_id>", methods=["POST"])
@login_required
def finalizar(evento_id):
    """Associação marca evento como finalizado ou reativa."""
    if session.get("modo_painel") != "associacao":
        flash("Disponível apenas em modo associação.", "danger")
        return redirect(url_for("painel.home"))
    if not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    ev = None
    try:
        cur.execute(
            "SELECT id, status, tipo FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
            (evento_id, id_assoc),
        )
        ev = cur.fetchone()
        if not ev:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))

        novo_status = "finalizado" if ev.get("status") != "finalizado" else "ativo"
        cur.execute("UPDATE eventos_competicoes SET status = %s WHERE id = %s", (novo_status, evento_id))
        conn.commit()
        if novo_status == "finalizado":
            flash("Evento finalizado.", "success")
        else:
            flash("Evento reativado.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(_url_lista_eventos_competicoes(ev.get("tipo")) if ev else url_for("eventos_competicoes.lista"))


@bp_eventos_competicoes.route("/excluir/<int:evento_id>", methods=["POST"])
@login_required
def excluir(evento_id):
    """Associação remove permanentemente o evento ou competição e dados vinculados."""
    if session.get("modo_painel") != "associacao":
        flash("Disponível apenas em modo associação.", "danger")
        return redirect(url_for("painel.home"))
    if not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        flash("Selecione a associação.", "warning")
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    ev = None
    try:
        cur.execute(
            "SELECT id, nome, tipo FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
            (evento_id, id_assoc),
        )
        ev = cur.fetchone()
        if not ev:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))

        cur.execute(
            "SELECT caminho_arquivo FROM eventos_competicoes_anexos WHERE evento_id = %s",
            (evento_id,),
        )
        anexo_rows = cur.fetchall()
        caminhos = [r["caminho_arquivo"] for r in anexo_rows if r.get("caminho_arquivo")]

        try:
            cur.execute(
                """
                DELETE FROM eventos
                WHERE evento_competicao_id = %s AND origem_sincronizacao = %s
                """,
                (evento_id, "eventos_competicoes"),
            )
        except Exception as ex_cal:
            current_app.logger.warning(
                "Excluir evento %s: calendário não atualizado (%s)", evento_id, ex_cal
            )

        cur.execute(
            "DELETE FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
            (evento_id, id_assoc),
        )
        if cur.rowcount == 0:
            conn.rollback()
            flash("Evento não encontrado.", "danger")
            return redirect(_url_lista_eventos_competicoes(ev.get("tipo")))

        conn.commit()

        base_upload = os.path.join(current_app.root_path, "static", "uploads", UPLOAD_ANEXOS)
        for rel in caminhos:
            fp = os.path.join(base_upload, rel)
            try:
                if os.path.isfile(fp):
                    os.remove(fp)
            except OSError:
                pass

        flash(f"«{ev['nome']}» foi excluído permanentemente.", "success")
    except Exception:
        conn.rollback()
        current_app.logger.exception("Erro ao excluir evento/competição id=%s", evento_id)
        flash(
            "Não foi possível excluir. Verifique vínculos no banco ou tente novamente.",
            "danger",
        )
    finally:
        cur.close()
        conn.close()
    return redirect(_url_lista_eventos_competicoes(ev.get("tipo")) if ev else url_for("eventos_competicoes.lista"))
