"""Exportação, impressão, categorias por aproximação e planilhas de inscrição.
Mesmo blueprint dos eventos."""
import json
import os
from datetime import datetime, date
from io import BytesIO
from flask import render_template, redirect, url_for, flash, request, session, Response, jsonify, send_file, current_app, abort
from flask_login import login_required, current_user
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _academia_anchor_inscricao_avulsa, _agrupar_inscricoes_por_academia_categoria,
    _as_texto_mysql, _back_por_tipo_e_modo, _campos_form_efetivos_para_inscricoes,
    _categoria_aprox_para_atleta, _dados_form_inscricao_como_dict, _evento_encerrado,
    _fetch_inscricoes_consolidar_associacao, _inserir_inscricao_avulso_simples,
    _normalizar_sexo_planilha, _parse_data_nascimento_avulso, _sexo_mfo_para_aprox,
    bp_eventos_competicoes,
)


def _data_bruta_para_aprox(val):
    if val is None:
        return None
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    return s if s else None


def _sexo_para_aprox_inscricao(dados, aluno_row):
    if not isinstance(dados, dict):
        dados = {}
    for k in ("sexo", "genero", "gênero", "genero_aluno", "Genero"):
        s = _sexo_mfo_para_aprox(dados.get(k))
        if s:
            return s
    if aluno_row and aluno_row.get("sexo") is not None:
        return _sexo_mfo_para_aprox(aluno_row.get("sexo"))
    return ""


def _dados_obter_nascimento_aprox(dados, aluno_row):
    """Primeira data de nascimento encontrada no JSON (várias chaves possíveis) ou no cadastro do aluno."""
    if not isinstance(dados, dict):
        dados = {}
    for k in (
        "data_nascimento",
        "dataNascimento",
        "data_nasc",
        "nascimento",
        "dt_nascimento",
        "dn",
        "data de nascimento",
    ):
        v = dados.get(k)
        if v is not None and str(v).strip() not in ("", "None", "null", "undefined"):
            return v
    if aluno_row:
        return aluno_row.get("data_nascimento")
    return None


def _dados_obter_peso_bruto_aprox(dados, aluno_row):
    """Peso em kg no JSON (várias chaves) ou cadastro do aluno."""
    if not isinstance(dados, dict):
        dados = {}
    for k in ("peso", "peso_kg", "pesoKg", "weight", "peso (kg)", "Peso"):
        v = dados.get(k)
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        try:
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                if float(v) > 0:
                    return v
            else:
                s = str(v).strip().replace(",", ".")
                if s and float(s) > 0:
                    return v
        except (TypeError, ValueError):
            continue
    if aluno_row is not None and aluno_row.get("peso") not in (None, ""):
        return aluno_row.get("peso")
    return None


def _recalcular_todas_inscricoes_categorias_aprox(cur, evento_id):
    """
    Atualiza dados_form.categoria e categoria_aprox_id para todas as inscrições do evento.
    Usa dados do JSON e, se houver aluno_id, completa com data_nascimento, sexo e peso do cadastro.
    Retorna (n_linhas_alteradas_no_banco, n_inscricoes_sem_categoria_apos).
    """
    cur.execute(
        """
        SELECT id, aluno_id, dados_form
        FROM eventos_competicoes_inscricoes
        WHERE evento_id = %s
        """,
        (evento_id,),
    )
    inscricoes = cur.fetchall()
    aluno_cache = {}
    n_updates = 0
    n_sem_cat = 0

    for ins in inscricoes:
        dados = _dados_form_inscricao_como_dict(ins.get("dados_form"))
        aluno_row = None
        aid = ins.get("aluno_id")
        if aid:
            if aid not in aluno_cache:
                cur.execute(
                    "SELECT data_nascimento, sexo, peso FROM alunos WHERE id = %s LIMIT 1",
                    (aid,),
                )
                aluno_cache[aid] = cur.fetchone()
            aluno_row = aluno_cache.get(aid)

        data_raw = _dados_obter_nascimento_aprox(dados, aluno_row)
        if data_raw is not None:
            data_raw = _data_bruta_para_aprox(data_raw)
        genero = _sexo_para_aprox_inscricao(dados, aluno_row)
        peso_raw = _dados_obter_peso_bruto_aprox(dados, aluno_row)

        cn, ci = _categoria_aprox_para_atleta(cur, evento_id, data_raw, genero, peso_raw)
        if not cn:
            n_sem_cat += 1
            if dados.get("categoria") is not None or dados.get("categoria_aprox_id") is not None:
                dados.pop("categoria", None)
                dados.pop("categoria_aprox_id", None)
                cur.execute(
                    "UPDATE eventos_competicoes_inscricoes SET dados_form = %s WHERE id = %s",
                    (json.dumps(dados, ensure_ascii=False), ins["id"]),
                )
                n_updates += 1
            continue

        # Gravar no JSON data ISO, sexo e peso efetivos do cálculo (inclui complemento pelo cadastro do aluno).
        di = _parse_data_nascimento_avulso(data_raw)
        if di:
            dados["data_nascimento"] = di
        if genero in ("M", "F", "O"):
            dados["sexo"] = genero
        try:
            pf = float(str(peso_raw).strip().replace(",", ".")) if peso_raw not in (None, "") else None
            if pf is not None and pf > 0:
                dados["peso"] = pf
        except (TypeError, ValueError):
            pass

        ci_int = int(ci) if ci is not None else None
        dados["categoria"] = cn
        dados["categoria_aprox_id"] = ci_int
        cur.execute(
            "UPDATE eventos_competicoes_inscricoes SET dados_form = %s WHERE id = %s",
            (json.dumps(dados, ensure_ascii=False), ins["id"]),
        )
        n_updates += 1

    return n_updates, n_sem_cat


@bp_eventos_competicoes.route("/<int:evento_id>/importar-inscricoes-excel", methods=["GET", "POST"])
@login_required
def importar_inscricoes_excel(evento_id):
    """Importa planilha .xlsx: nome, data nascimento, peso; professor e local opcionais; categoria opcional no modo padrão.
    Em competição com categorias por aproximação, exige coluna sexo (M/F/O) e define categoria automaticamente."""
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
    try:
        _emb_imp = (request.args.get("embed") or request.form.get("embed") or "").strip().lower() in (
            "1",
            "true",
            "yes",
        )

        def _url_importar():
            _q = {}
            if _emb_imp:
                _q["embed"] = 1
            return url_for("eventos_competicoes.importar_inscricoes_excel", evento_id=evento_id, **_q)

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
        cat_modo_imp = _as_texto_mysql(ev.get("categorias_modo")) or "padrao"
        modo = ev.get("inscricao_modo") or "academias_formulario"
        if modo not in ("publico_avulso", "misto"):
            flash("Importação disponível apenas em modo avulso ou misto.", "warning")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))
        if _evento_encerrado(ev):
            flash("Prazo encerrado.", "warning")
            return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))

        academia_id = _academia_anchor_inscricao_avulsa(cur, evento_id)
        if not academia_id:
            flash("Cadastre academias na associação.", "danger")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))

        if request.method == "POST":
            from utils.upload_seguro import validar_upload, UploadInvalido
            f = request.files.get("planilha")
            _planilha_ok = False
            if not f or not f.filename:
                flash("Selecione um arquivo .xlsx.", "danger")
            else:
                try:
                    validar_upload(f, categorias=["planilha"])
                    _planilha_ok = True
                except UploadInvalido as _e:
                    flash(str(_e), "danger")

            if _planilha_ok:
                try:
                    from openpyxl import load_workbook
                except ImportError:
                    flash("Biblioteca openpyxl não instalada.", "danger")
                    return redirect(_url_importar())

                import tempfile

                tmp_path = None
                try:
                    fd, tmp_path = tempfile.mkstemp(suffix=".xlsx")
                    os.close(fd)
                    f.save(tmp_path)
                    wb = load_workbook(filename=tmp_path, read_only=True, data_only=True)
                    ws = wb.active
                    rows = list(ws.iter_rows(values_only=True))
                    wb.close()
                finally:
                    if tmp_path:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass

                if len(rows) < 2:
                    flash("Planilha vazia ou só com cabeçalho.", "danger")
                    return redirect(_url_importar())

                header = [str(h).strip().lower() if h is not None else "" for h in rows[0]]

                def col_idx(*aliases):
                    for a in aliases:
                        a = a.lower()
                        for i, h in enumerate(header):
                            if not h:
                                continue
                            if h == a or a in h or h in a:
                                return i
                    return None

                ic_nome = col_idx("nome", "nome completo", "atleta")
                ic_dn = col_idx("data nascimento", "nascimento", "data_nascimento", "dt nasc")
                ic_peso = col_idx("peso")
                ic_prof = col_idx("professor", "sensei")
                ic_loc = col_idx("local de treino", "local treino", "local", "dojo", "academia")
                ic_cat = col_idx("categoria", "cat")
                ic_sexo = col_idx("sexo", "gênero", "genero", "género")
                if ic_nome is None or ic_dn is None or ic_peso is None:
                    flash(
                        "Cabeçalho deve incluir colunas reconhecíveis: nome (ou nome completo), data de nascimento, peso. "
                        "Professor e local de treino são recomendados.",
                        "danger",
                    )
                    return redirect(_url_importar())
                if cat_modo_imp == "aproximacao" and ic_sexo is None:
                    flash(
                        "Nesta competição as categorias são por aproximação: inclua uma coluna «sexo» (M, F ou O) na planilha.",
                        "danger",
                    )
                    return redirect(_url_importar())

                ok = 0
                erros = []
                for ri, row in enumerate(rows[1:], start=2):
                    if not row or all(v is None or str(v).strip() == "" for v in row):
                        continue
                    def cell(i):
                        if i is None or i >= len(row):
                            return None
                        return row[i]

                    nome = cell(ic_nome)
                    nome = str(nome).strip() if nome is not None else ""
                    if not nome:
                        continue
                    data_nasc = _parse_data_nascimento_avulso(cell(ic_dn))
                    peso_raw = cell(ic_peso)
                    try:
                        if peso_raw is None or str(peso_raw).strip() == "":
                            peso_val = None
                        else:
                            peso_val = float(str(peso_raw).replace(",", "."))
                    except ValueError:
                        peso_val = None
                    professor = str(cell(ic_prof) or "").strip()
                    local_treino = str(cell(ic_loc) or "").strip()
                    categoria = str(cell(ic_cat) or "").strip() if ic_cat is not None else ""
                    if not data_nasc or peso_val is None:
                        erros.append(f"Linha {ri}: data ou peso inválido para «{nome[:40]}»")
                        continue
                    sexo_cel = _normalizar_sexo_planilha(cell(ic_sexo)) if ic_sexo is not None else None
                    categoria_aprox_id = None
                    sexo_ins = None
                    if cat_modo_imp == "aproximacao":
                        if not sexo_cel:
                            erros.append(f"Linha {ri}: sexo inválido ou vazio para «{nome[:40]}»")
                            continue
                        sexo_ins = sexo_cel
                        cn, ci = _categoria_aprox_para_atleta(
                            cur,
                            evento_id,
                            cell(ic_dn),
                            sexo_cel,
                            peso_val,
                        )
                        if cn and ci:
                            categoria, categoria_aprox_id = cn, ci
                        else:
                            categoria = ""
                            categoria_aprox_id = None
                    elif sexo_cel:
                        sexo_ins = sexo_cel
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
                        "planilha_excel",
                        categoria_aprox_id=categoria_aprox_id,
                        sexo_aluno=sexo_ins,
                    )
                    ok += 1
                conn.commit()
                flash(f"Importadas {ok} inscrição(ões)." + (f" Avisos: {len(erros)} linhas ignoradas." if erros else ""), "success")
                if erros:
                    for e in erros[:15]:
                        flash(e, "warning")
                if _emb_imp:
                    return render_template(
                        "eventos_competicoes/inscricao_sucesso_recarrega.html",
                        evento_id=evento_id,
                    )
                return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))

        return render_template(
            "eventos_competicoes/importar_inscricoes_excel.html",
            evento=ev,
            back_url=url_for("eventos_competicoes.consolidar", evento_id=evento_id),
            url_modelo=url_for("eventos_competicoes.modelo_planilha_inscricoes", evento_id=evento_id),
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/modelo-planilha-inscricoes.xlsx")
@login_required
def modelo_planilha_inscricoes(evento_id):
    if session.get("modo_painel") != "associacao":
        abort(403)
    if not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        abort(403)
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
            (evento_id, id_assoc),
        )
        if not cur.fetchone():
            abort(404)
    finally:
        cur.close()
        conn.close()

    try:
        from openpyxl import Workbook
    except ImportError:
        abort(503)

    wb = Workbook()
    ws = wb.active
    ws.title = "Inscrições"
    ws.append(
        [
            "Nome completo",
            "Data nascimento",
            "Peso",
            "Sexo (M/F/O)",
            "Professor",
            "Local de treino",
            "Categoria (opcional)",
        ]
    )
    ws.append(
        [
            "Exemplo Silva",
            "2010-05-20",
            "45.5",
            "M",
            "João Sensei",
            "Academia Central",
            "",
        ]
    )
    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return send_file(
        bio,
        as_attachment=True,
        download_name="modelo_inscricoes_competicao.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp_eventos_competicoes.route("/<int:evento_id>/configuracao-exportacao", methods=["GET"])
@login_required
def get_configuracao_exportacao(evento_id):
    """Retorna configuração de exportação salva."""
    if session.get("modo_painel") != "associacao" or not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        return jsonify({"error": "Acesso negado"}), 403
    
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        return jsonify({"error": "Associação não encontrada"}), 404
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT configuracao_exportacao FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
            (evento_id, id_assoc))
        ev = cur.fetchone()
        if not ev:
            return jsonify({"error": "Evento não encontrado"}), 404
        
        config = None
        if ev.get("configuracao_exportacao"):
            try:
                config = json.loads(ev["configuracao_exportacao"]) if isinstance(ev["configuracao_exportacao"], str) else ev["configuracao_exportacao"]
            except Exception:
                pass
        
        return jsonify({"campos": config.get("campos", []) if config else []})
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/configuracao-exportacao", methods=["POST"])
@login_required
def salvar_configuracao_exportacao(evento_id):
    """Salva configuração de exportação."""
    if session.get("modo_painel") != "associacao" or not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        return jsonify({"success": False, "error": "Acesso negado"}), 403
    
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        return jsonify({"success": False, "error": "Associação não encontrada"}), 404
    
    data = request.get_json()
    campos = data.get("campos", [])
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Verificar se evento existe e pertence à associação
        cur.execute("SELECT id FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
            (evento_id, id_assoc))
        if not cur.fetchone():
            return jsonify({"success": False, "error": "Evento não encontrado"}), 404
        
        config = json.dumps({"campos": campos}, ensure_ascii=False)
        cur.execute("UPDATE eventos_competicoes SET configuracao_exportacao = %s WHERE id = %s",
            (config, evento_id))
        conn.commit()
        
        return jsonify({"success": True})
    except Exception as e:
        conn.rollback()
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/configurar-impressao")
@login_required
def configurar_impressao(evento_id):
    """Página de configuração de impressão/exportação com opções de escala e layout."""
    try:
        if session.get("modo_painel") != "associacao" or not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
            flash("Acesso negado.", "danger")
            return redirect(url_for("painel.home"))
        id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
        if not id_assoc:
            return redirect(url_for("associacao.gerenciamento_associacao"))

        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute("""
                SELECT ec.id, ec.nome, ec.data_fim, ec.id_formulario, ec.configuracao_exportacao
                FROM eventos_competicoes ec WHERE ec.id = %s AND ec.id_associacao = %s
            """, (evento_id, id_assoc))
            ev = cur.fetchone()
            if not ev:
                flash("Evento não encontrado.", "danger")
                return redirect(url_for("eventos_competicoes.lista"))

            todas_inscricoes_cfg = _fetch_inscricoes_consolidar_associacao(cur, evento_id, id_assoc)
            campos_form = _campos_form_efetivos_para_inscricoes(
                cur, ev.get("id_formulario"), todas_inscricoes_cfg
            )
            
            # Buscar configuração de exportação salva
            configuracao_exportacao = None
            try:
                if ev.get("configuracao_exportacao"):
                    try:
                        config_str = ev["configuracao_exportacao"]
                        if isinstance(config_str, str) and config_str.strip():
                            configuracao_exportacao = json.loads(config_str)
                        elif isinstance(config_str, dict):
                            configuracao_exportacao = config_str
                    except (json.JSONDecodeError, TypeError) as e:
                        import logging
                        logging.warning(f"Erro ao parsear configuracao_exportacao: {e}")
                        pass
            except Exception as e:
                import logging
                logging.warning(f"Erro ao buscar configuracao_exportacao: {e}")
                pass

            # Obter tipo de agrupamento (padrão: academia)
            agrupamento = request.args.get("agrupamento", "academia")
            
            # Buscar algumas inscrições para preview (limitar a 10 para performance)
            cur.execute("""
                SELECT i.id, i.dados_form, ac.nome as academia_nome, a.nome as aluno_nome
                FROM eventos_competicoes_inscricoes i
                INNER JOIN academias ac ON ac.id = i.academia_id
                LEFT JOIN alunos a ON a.id = i.aluno_id
                WHERE i.evento_id = %s AND i.status = 'enviada' AND ac.id_associacao = %s
                ORDER BY ac.nome, a.nome
                LIMIT 10
            """, (evento_id, id_assoc))
            preview_inscricoes_raw = cur.fetchall()
            
            # Processar dados_form de JSON string para dict
            preview_inscricoes = []
            for insc in preview_inscricoes_raw:
                dados_form_parsed = {}
                if insc.get("dados_form"):
                    try:
                        if isinstance(insc["dados_form"], str):
                            dados_form_parsed = json.loads(insc["dados_form"])
                        elif isinstance(insc["dados_form"], dict):
                            dados_form_parsed = insc["dados_form"]
                    except (json.JSONDecodeError, TypeError):
                        dados_form_parsed = {}
                preview_inscricoes.append({
                    "id": insc.get("id"),
                    "dados_form": dados_form_parsed,
                    "academia_nome": insc.get("academia_nome"),
                    "aluno_nome": insc.get("aluno_nome")
                })
            
            return render_template("eventos_competicoes/configurar_impressao.html",
                evento=ev, campos_form=campos_form, agrupamento=agrupamento,
                configuracao_exportacao=configuracao_exportacao or {},
                preview_inscricoes=preview_inscricoes,
                back_url=url_for("eventos_competicoes.consolidar", evento_id=evento_id))
        finally:
            cur.close()
            conn.close()
    except Exception as e:
        import logging
        logging.error(f"Erro em configurar_impressao: {e}", exc_info=True)
        flash(f"Erro ao carregar página de configuração: {str(e)}", "danger")
        return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))


@bp_eventos_competicoes.route("/<int:evento_id>/imprimir")
@login_required
def imprimir(evento_id):
    """Página de impressão otimizada com configurações de escala."""
    if session.get("modo_painel") != "associacao" or not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""
            SELECT ec.id, ec.nome, ec.data_fim, ec.id_formulario
            FROM eventos_competicoes ec WHERE ec.id = %s AND ec.id_associacao = %s
        """, (evento_id, id_assoc))
        ev = cur.fetchone()
        if not ev:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))

        # Obter campos selecionados e configurações
        campos_selecionados = request.args.getlist("campos")
        agrupamento = request.args.get("agrupamento", "academia")
        escala = request.args.get("escala", "100", type=int)
        tamanho_fonte = request.args.get("tamanho_fonte", "10", type=int)
        orientacao = request.args.get("orientacao", "paisagem")
        margem_vertical = request.args.get("margem_vertical", "20", type=int)
        margem_horizontal = request.args.get("margem_horizontal", "20", type=int)
        
        # Obter parâmetros de ordenação
        ordenar_por = request.args.get("ordenar_por", "")
        ordenar_direcao = request.args.get("ordenar_direcao", "asc").upper()
        
        inscricoes = _fetch_inscricoes_consolidar_associacao(cur, evento_id, id_assoc)
        campos_form = _campos_form_efetivos_para_inscricoes(cur, ev.get("id_formulario"), inscricoes)

        # Aplicar ordenação por campo do formulário se especificado
        if ordenar_por and ordenar_por in {c["campo_chave"] for c in campos_form}:
            def get_sort_value(row):
                dados_form_str = row.get("dados_form")
                if dados_form_str:
                    try:
                        if isinstance(dados_form_str, str):
                            dados = json.loads(dados_form_str)
                        else:
                            dados = dados_form_str
                    except (json.JSONDecodeError, TypeError):
                        dados = {}
                else:
                    dados = {}
                valor = dados.get(ordenar_por, "")
                # Tentar converter para número se possível
                try:
                    if isinstance(valor, (int, float)):
                        return (0, valor)
                    valor_str = str(valor).strip()
                    if valor_str.replace('.', '').replace('-', '').isdigit():
                        return (0, float(valor_str))
                except (ValueError, TypeError):
                    pass
                return (1, str(valor).lower())
            
            inscricoes.sort(key=get_sort_value, reverse=(ordenar_direcao == "DESC"))

        academias_com_inscricoes = _agrupar_inscricoes_por_academia_categoria(inscricoes)

        # Calcular totais
        for ac_id, ac_data in academias_com_inscricoes.items():
            try:
                total_por_categoria = {cat: len(alunos) for cat, alunos in ac_data.get("categorias", {}).items()}
                ac_data["total_inscritos"] = sum(total_por_categoria.values())
                ac_data["total_por_categoria"] = total_por_categoria
            except Exception:
                ac_data["total_inscritos"] = 0
                ac_data["total_por_categoria"] = {}

        # Preparar agrupamento por categoria também
        categorias_com_inscricoes = {}
        for ac_id, ac_data in academias_com_inscricoes.items():
            for categoria, alunos in ac_data.get("categorias", {}).items():
                if categoria not in categorias_com_inscricoes:
                    categorias_com_inscricoes[categoria] = {
                        "academias": {},
                        "total_inscritos": 0
                    }
                for aluno in alunos:
                    academia_nome = ac_data.get("academia_nome", "Academia Desconhecida")
                    if academia_nome not in categorias_com_inscricoes[categoria]["academias"]:
                        categorias_com_inscricoes[categoria]["academias"][academia_nome] = []
                    categorias_com_inscricoes[categoria]["academias"][academia_nome].append(aluno)
        
        for categoria, cat_data in categorias_com_inscricoes.items():
            total = sum(len(alunos) for alunos in cat_data["academias"].values())
            cat_data["total_inscritos"] = total

        # Filtrar campos se selecionados e manter ordem da URL
        campos_para_imprimir = []
        if campos_selecionados:
            campos_map = {c["campo_chave"]: c for c in campos_form}
            for campo_chave in campos_selecionados:
                if campo_chave in campos_map:
                    campos_para_imprimir.append(campos_map[campo_chave])
        else:
            campos_para_imprimir = campos_form
        
        # Preparar inscrições simples para impressão (sem agrupamento complexo)
        inscricoes_para_imprimir = []
        for insc in inscricoes:
            try:
                dados_form_str = insc.get("dados_form")
                if dados_form_str:
                    try:
                        if isinstance(dados_form_str, str):
                            dados = json.loads(dados_form_str)
                        else:
                            dados = dados_form_str
                    except (json.JSONDecodeError, TypeError):
                        dados = {}
                else:
                    dados = {}
                
                inscricoes_para_imprimir.append({
                    "id": insc.get("id"),
                    "aluno_nome": insc.get("aluno_nome") or "Avulso",
                    "academia_nome": insc.get("academia_nome") or "Academia Desconhecida",
                    "dados_form": dados
                })
            except Exception as e:
                import logging
                logging.error(f"Erro ao processar inscrição para impressão {insc.get('id')}: {e}")
                continue

        # Função helper para formatação de valores (mesma lógica do consolidar)
        def _formatar_valor(campo_chave, valor):
            if campo_chave == 'sexo':
                if valor == 'M':
                    return 'Masculino'
                elif valor == 'F':
                    return 'Feminino'
                return valor or '-'
            elif campo_chave in ['data_nascimento', 'ultimo_exame_faixa', 'rg_data_emissao', 'data_cadastro_zempo']:
                if valor:
                    try:
                        if isinstance(valor, str) and len(valor) >= 10:
                            if '-' in valor[:10]:
                                # Formato ISO: YYYY-MM-DD
                                return f"{valor[8:10]}/{valor[5:7]}/{valor[0:4]}"
                    except Exception:
                        pass
                return valor or '-'
            return valor or '-'

        return render_template("eventos_competicoes/imprimir.html",
            evento=ev, academias_com_inscricoes=academias_com_inscricoes,
            categorias_com_inscricoes=categorias_com_inscricoes,
            campos_form=campos_para_imprimir, agrupamento=agrupamento,
            escala=escala, tamanho_fonte=tamanho_fonte,
            orientacao=orientacao, margem_vertical=margem_vertical,
            margem_horizontal=margem_horizontal,
            inscricoes_para_imprimir=inscricoes_para_imprimir)
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/exportar")
@login_required
def exportar(evento_id):
    """Exporta inscrições em PDF ou Excel conforme formato."""
    fmt = request.args.get("formato", "excel").lower()
    campos_selecionados = request.args.getlist("campos")  # Lista de campos selecionados
    
    # Filtrar campos vazios ou inválidos
    campos_selecionados = [c for c in campos_selecionados if c and c.strip() and c.strip().lower() not in ("aluno", "academia")]
    
    if session.get("modo_painel") != "associacao" or not (current_user.has_role("gestor_associacao") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    if not id_assoc:
        return redirect(url_for("associacao.gerenciamento_associacao"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, nome, id_formulario, configuracao_exportacao FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
            (evento_id, id_assoc))
        ev = cur.fetchone()
        if not ev:
            return redirect(url_for("eventos_competicoes.lista"))

        rows = _fetch_inscricoes_consolidar_associacao(cur, evento_id, id_assoc)
        campos_form = _campos_form_efetivos_para_inscricoes(cur, ev.get("id_formulario"), rows)
        config = None
        if ev.get("configuracao_exportacao"):
            try:
                config = (
                    json.loads(ev["configuracao_exportacao"])
                    if isinstance(ev["configuracao_exportacao"], str)
                    else ev["configuracao_exportacao"]
                )
            except Exception:
                pass
        
        # Se campos foram selecionados via URL, usar eles; senão, usar configuração salva ou todos
        if campos_selecionados:
            # Filtrar campos_form pelos selecionados e manter ordem
            campos_para_exportar = []
            for chave in campos_selecionados:
                # Ignorar campos vazios ou inválidos
                if not chave or chave.strip() == "":
                    continue
                campo = next((c for c in campos_form if c["campo_chave"] == chave), None)
                if campo:
                    campos_para_exportar.append(campo)
                # Se campo não encontrado, não adicionar (evitar campos inválidos)
        else:
            if config and config.get("campos"):
                # Ordenar campos_form conforme configuração
                ordem_map = {c["chave"]: idx for idx, c in enumerate(config["campos"])}
                campos_para_exportar = sorted(
                    [c for c in campos_form if c["campo_chave"] in ordem_map],
                    key=lambda x: ordem_map.get(x["campo_chave"], 999)
                )
            else:
                # Usar todos os campos na ordem padrão
                campos_para_exportar = campos_form
        
        # Obter orientação do PDF (da configuração salva ou da URL, padrão: paisagem)
        orientacao_pdf = "paisagem"
        if campos_selecionados:
            # Se há campos na URL, tentar pegar orientação da URL também
            orientacao_url = request.args.get("orientacao", "").lower()
            if orientacao_url in ("paisagem", "retrato"):
                orientacao_pdf = orientacao_url
        elif config and config.get("orientacao_pdf"):
            orientacao_pdf = config.get("orientacao_pdf", "paisagem")
        
        # Garantir que labels e chaves correspondem APENAS aos campos selecionados
        # Remover qualquer campo que não esteja na lista de campos do formulário
        campos_validos_chaves = {c["campo_chave"] for c in campos_form}
        campos_para_exportar = [c for c in campos_para_exportar if c["campo_chave"] in campos_validos_chaves]
        
        labels = [c["label"] for c in campos_para_exportar]
        chaves = [c["campo_chave"] for c in campos_para_exportar]

        cur.execute("SELECT nome FROM associacoes WHERE id = %s", (id_assoc,))
        assoc_row = cur.fetchone()
        assoc_nome = assoc_row["nome"] if assoc_row else ""

        # Obter parâmetros de ordenação
        ordenar_por = request.args.get("ordenar_por", "")
        ordenar_direcao = request.args.get("ordenar_direcao", "asc").upper()
        
        # Construir ORDER BY dinâmico
        order_by = "ac.nome, a.nome"  # Padrão
        if ordenar_por:
            # Validar campo de ordenação (precisa estar nos campos do formulário)
            campos_validos = {c["campo_chave"] for c in campos_form}
            if ordenar_por in campos_validos:
                # Ordenação será feita após parsear JSON, então manteremos ordem padrão aqui
                # e ordenaremos depois no Python
                order_by = "ac.nome, a.nome"
            else:
                order_by = "ac.nome, a.nome"
        
        # Aplicar ordenação por campo do formulário se especificado
        if ordenar_por and ordenar_por in {c["campo_chave"] for c in campos_form}:
            def get_sort_value(row):
                dados_form_str = row.get("dados_form")
                if dados_form_str:
                    try:
                        if isinstance(dados_form_str, str):
                            dados = json.loads(dados_form_str)
                        else:
                            dados = dados_form_str
                    except (json.JSONDecodeError, TypeError):
                        dados = {}
                else:
                    dados = {}
                valor = dados.get(ordenar_por, "")
                # Tentar converter para número se possível
                try:
                    if isinstance(valor, (int, float)):
                        return (0, valor)
                    valor_str = str(valor).strip()
                    if valor_str.replace('.', '').replace('-', '').isdigit():
                        return (0, float(valor_str))
                except (ValueError, TypeError):
                    pass
                return (1, str(valor).lower())
            
            rows.sort(key=get_sort_value, reverse=(ordenar_direcao == "DESC"))
    finally:
        cur.close()
        conn.close()

    def _formatar_valor(chave, val):
        """Formata valor: sexo M/F -> Masculino/Feminino; datas -> dd/mm/yyyy."""
        if val is None or val == "":
            return ""
        s = str(val).strip()
        if chave == "sexo":
            if s.upper() == "M":
                return "Masculino"
            if s.upper() == "F":
                return "Feminino"
            return s
        if chave in ("data_nascimento", "ultimo_exame_faixa", "rg_data_emissao", "data_cadastro_zempo"):
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
                try:
                    d = datetime.strptime(s[:10], fmt)
                    return d.strftime("%d/%m/%Y")
                except (ValueError, TypeError):
                    continue
        return s

    if fmt == "excel":
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill, Alignment
            from io import BytesIO
            
            # Criar workbook e worksheet
            wb = Workbook()
            ws = wb.active
            ws.title = "Inscrições"
            
            # Estilizar cabeçalho
            header_fill = PatternFill(start_color="366092", end_color="366092", fill_type="solid")
            header_font = Font(bold=True, color="FFFFFF", size=11)
            header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            
            # Montar header APENAS com os campos selecionados (incluindo coluna # como na prévia)
            # Adicionar coluna "#" no início
            cell_numero = ws.cell(row=1, column=1, value="#")
            cell_numero.fill = header_fill
            cell_numero.font = header_font
            cell_numero.alignment = header_alignment
            
            # Adicionar labels dos campos
            for col_idx, label in enumerate(labels, start=2):
                cell = ws.cell(row=1, column=col_idx, value=label)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = header_alignment
            
            # Ajustar largura das colunas automaticamente baseado no conteúdo
            max_widths = {}
            # Coluna "#" - largura fixa pequena
            col_letter_numero = ws.cell(row=1, column=1).column_letter
            max_widths[col_letter_numero] = 8  # Largura pequena para coluna "#"
            ws.column_dimensions[col_letter_numero].width = max_widths[col_letter_numero]
            
            # Ajustar largura das outras colunas
            for col_idx, campo in enumerate(campos_para_exportar, start=2):
                col_letter = ws.cell(row=1, column=col_idx).column_letter
                # Começar com largura do cabeçalho
                max_width = len(str(labels[col_idx - 2])) + 2
                # Verificar conteúdo das células para encontrar maior valor
                for r in rows:
                    dados = json.loads(r["dados_form"]) if r.get("dados_form") else {}
                    k = campo["campo_chave"]
                    valor = dados.get(k, "")
                    if valor == "" and k == "id_academia":
                        valor = r.get("academia_nome", "")
                    elif valor == "" and k == "nome":
                        valor = r.get("aluno_nome", "")
                    valor_formatado = _formatar_valor(k, valor)
                    max_width = max(max_width, len(str(valor_formatado)) + 2)
                # Limitar entre mínimo e máximo
                max_widths[col_letter] = min(max(max_width, 10), 50)
                ws.column_dimensions[col_letter].width = max_widths[col_letter]
            
            # Adicionar dados nas linhas
            for row_idx, r in enumerate(rows, start=2):
                dados = json.loads(r["dados_form"]) if r.get("dados_form") else {}
                
                # Adicionar número da linha na primeira coluna
                cell_numero = ws.cell(row=row_idx, column=1, value=str(row_idx - 1))
                cell_numero.alignment = Alignment(vertical="top", horizontal="center")
                
                # Adicionar APENAS os campos selecionados
                for col_idx, campo in enumerate(campos_para_exportar, start=2):
                    k = campo["campo_chave"]
                    # Se o campo não estiver em dados_form, tentar buscar de outras fontes apenas se necessário
                    valor = dados.get(k, "")
                    if valor == "" and k == "id_academia":
                        # Se for id_academia e não tiver valor, buscar nome da academia do join
                        valor = r.get("academia_nome", "")
                    elif valor == "" and k == "nome":
                        # Se for nome e não tiver valor, buscar nome do aluno do join
                        valor = r.get("aluno_nome", "")
                    
                    # Formatar valor
                    valor_formatado = _formatar_valor(k, valor)
                    
                    # Adicionar célula
                    cell = ws.cell(row=row_idx, column=col_idx, value=valor_formatado)
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
            
            # Congelar primeira linha (cabeçalho)
            ws.freeze_panes = "A2"
            
            # Salvar em BytesIO
            output = BytesIO()
            wb.save(output)
            output.seek(0)
            
            resp = Response(output.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            resp.headers["Content-Disposition"] = f'attachment; filename="inscricoes_{ev["nome"][:30]}.xlsx"'
            return resp
        except ImportError:
            flash("Biblioteca openpyxl não instalada. Execute: pip install openpyxl", "warning")
            return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))
        except Exception as e:
            flash(f"Erro ao exportar: {e}", "danger")
            return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))

    # PDF: tabela única, orientação configurável (paisagem/retrato), evento no título, associação abaixo
    try:
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib import colors
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet
        from io import BytesIO
        buffer = BytesIO()
        
        # Obter configurações de impressão da URL
        escala_pdf = request.args.get("escala", "100", type=int)
        tamanho_fonte_pdf = request.args.get("tamanho_fonte", "10", type=int)
        margem_vertical = request.args.get("margem_vertical", "20", type=int)
        margem_horizontal = request.args.get("margem_horizontal", "20", type=int)
        
        # Usar orientação configurada (paisagem ou retrato)
        if orientacao_pdf == "retrato":
            page_size = A4
        else:
            page_size = landscape(A4)
        
        # Aplicar margens configuradas (converter mm para pontos: 1mm = 2.83465 pontos)
        left_margin = max(10, margem_horizontal * 2.83465)
        right_margin = max(10, margem_horizontal * 2.83465)
        top_margin = max(10, margem_vertical * 2.83465)
        bottom_margin = max(10, margem_vertical * 2.83465)
        
        doc = SimpleDocTemplate(buffer, pagesize=page_size, 
                                leftMargin=left_margin, rightMargin=right_margin, 
                                topMargin=top_margin, bottomMargin=bottom_margin)
        styles = getSampleStyleSheet()
        elements = []
        elements.append(Paragraph(f"<b>{ev['nome']}</b>", styles["Title"]))
        elements.append(Paragraph(assoc_nome, styles["Heading3"]))
        elements.append(Spacer(1, 12))
        
        # Montar header APENAS com os campos selecionados (incluindo coluna # como na prévia)
        tbl_header = ["#"] + labels  # Adicionar coluna "#" no início como na prévia
        tbl_rows = [tbl_header]
        for idx, r in enumerate(rows, start=1):
            dados = json.loads(r["dados_form"]) if r.get("dados_form") else {}
            linha = [str(idx)]  # Adicionar número da linha no início
            
            # Adicionar APENAS os campos selecionados na ordem correta
            for campo in campos_para_exportar:
                k = campo["campo_chave"]
                # Se o campo não estiver em dados_form, tentar buscar de outras fontes apenas se necessário
                valor = dados.get(k, "")
                if valor == "" and k == "id_academia":
                    # Se for id_academia e não tiver valor, buscar nome da academia do join
                    valor = r.get("academia_nome", "")
                elif valor == "" and k == "nome":
                    # Se for nome e não tiver valor, buscar nome do aluno do join
                    valor = r.get("aluno_nome", "Avulso")
                linha.append(_formatar_valor(k, valor))
            tbl_rows.append(linha)
        if len(tbl_rows) > 1:
            n_cols = len(tbl_header)
            # Calcular largura disponível considerando margens
            available_width = page_size[0] - left_margin - right_margin
            
            # Aplicar escala às larguras das colunas
            escala_factor = escala_pdf / 100.0
            # A coluna "#" deve ser menor (30 pontos), as outras dividem o espaço restante
            col_width_numero = 30 * escala_factor  # Coluna "#"
            largura_restante = (available_width - col_width_numero) * escala_factor
            base_col_width = largura_restante / (n_cols - 1) if n_cols > 1 else largura_restante
            col_widths = [max(20, col_width_numero)] + [max(30, base_col_width)] * (n_cols - 1)
            
            t = Table(tbl_rows, repeatRows=1, colWidths=col_widths)
            t.setStyle(TableStyle([
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), tamanho_fonte_pdf),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e0e0e0")),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ]))
            elements.append(t)
        else:
            elements.append(Paragraph("Nenhuma inscrição enviada.", styles["Normal"]))
        doc.build(elements)
        buffer.seek(0)
        resp = Response(buffer.getvalue(), mimetype="application/pdf")
        resp.headers["Content-Disposition"] = f'attachment; filename="inscricoes_{ev["nome"][:30]}.pdf"'
        return resp
    except ImportError:
        flash("Biblioteca reportlab não instalada. Use exportar em Excel.", "warning")
        return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))
    except Exception as e:
        flash(f"Erro ao gerar PDF: {e}", "danger")
        return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id))


@bp_eventos_competicoes.route("/buscar-categorias", methods=["POST"])
@login_required
def buscar_categorias():
    """Rota AJAX para buscar categorias disponíveis baseado em peso, idade e gênero."""
    try:
        peso = request.json.get("peso")
        data_nascimento = request.json.get("data_nascimento")
        genero = request.json.get("genero")
        
        if not peso or not data_nascimento or not genero:
            return Response(json.dumps({"categorias": []}), mimetype="application/json")
        
        # Calcular idade em ano civil
        try:
            from datetime import datetime as dt
            nasc = dt.strptime(data_nascimento[:10], "%Y-%m-%d").date()
            hoje = date.today()
            idade_ano_civil = hoje.year - nasc.year
        except Exception:
            return Response(json.dumps({"categorias": []}), mimetype="application/json")
        
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            genero_upper = genero.upper()
            if genero_upper not in ("M", "F"):
                return Response(json.dumps({"categorias": []}), mimetype="application/json")
            
            peso_float = float(peso)
            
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
            
            categorias = cur.fetchall()
            return Response(json.dumps({"categorias": categorias}), mimetype="application/json")
        finally:
            cur.close()
            conn.close()
    except Exception as e:
        return Response(json.dumps({"categorias": [], "erro": str(e)}), mimetype="application/json")


@bp_eventos_competicoes.route("/<int:evento_id>/categorias-aproximacao", methods=["GET", "POST"])
@login_required
def evento_categorias_aproximacao(evento_id):
    """Categorias próprias da competição (modo aproximação), para uso no placar."""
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
                FROM eventos_competicoes
                WHERE id = %s AND id_associacao = %s
                """,
                (evento_id, id_assoc),
            )
        except Exception as ex_ev:
            err_ev = str(ex_ev).lower()
            if "categorias_modo" in err_ev or "1054" in err_ev or "unknown column" in err_ev:
                cur.execute(
                    "SELECT id, nome, tipo FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
                    (evento_id, id_assoc),
                )
            else:
                raise
        evento = cur.fetchone()
        if not evento:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        if "categorias_modo" not in evento:
            evento["categorias_modo"] = "padrao"
        if evento.get("tipo") != "competicao":
            flash("Categorias por aproximação existem apenas em competições.", "warning")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))
        if evento.get("categorias_modo") != "aproximacao":
            flash("Ative 'Categorias por aproximação' na edição da competição para usar esta tela.", "info")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))

        if request.method == "POST":
            del_id = request.form.get("delete_id", type=int)
            if del_id:
                cur.execute(
                    """
                    DELETE FROM eventos_competicoes_categorias_aprox
                    WHERE id = %s AND evento_id = %s
                    """,
                    (del_id, evento_id),
                )
                n_upd_del, n_sem_del = _recalcular_todas_inscricoes_categorias_aprox(cur, evento_id)
                conn.commit()
                flash("Categoria removida.", "success")
                flash(
                    f"Inscrições recalculadas automaticamente: {n_upd_del} atualizada(s), {n_sem_del} sem categoria.",
                    "info" if n_sem_del > 0 else "success",
                )
                _k_apx = {}
                if (request.args.get("embed") or request.form.get("embed") or "").strip().lower() in (
                    "1",
                    "true",
                    "yes",
                ):
                    _k_apx["embed"] = 1
                return redirect(
                    url_for("eventos_competicoes.evento_categorias_aproximacao", evento_id=evento_id, **_k_apx)
                )

            update_id = request.form.get("update_id", type=int)
            if update_id:
                nome_up = (request.form.get("nome") or "").strip()
                if not nome_up:
                    flash("Informe o nome da faixa.", "danger")
                else:
                    cur.execute(
                        """
                        SELECT id, nome FROM eventos_competicoes_categorias_aprox
                        WHERE id = %s AND evento_id = %s
                        """,
                        (update_id, evento_id),
                    )
                    row_old = cur.fetchone()
                    if not row_old:
                        flash("Faixa não encontrada.", "danger")
                    else:
                        nome_antigo = (row_old.get("nome") or "").strip()

                        def _opt_int_aprox_u(k):
                            v = (request.form.get(k) or "").strip()
                            if not v:
                                return None
                            try:
                                return int(v)
                            except ValueError:
                                return None

                        def _opt_decimal_aprox_u(k):
                            v = (request.form.get(k) or "").strip().replace(",", ".")
                            if not v:
                                return None
                            try:
                                return float(v)
                            except ValueError:
                                return None

                        ano_nasc_min_u = _opt_int_aprox_u("ano_nasc_min")
                        ano_nasc_max_u = _opt_int_aprox_u("ano_nasc_max")
                        ga_u = (request.form.get("genero_aprox") or "A").strip().upper()[:1]
                        genero_aprox_u = ga_u if ga_u in ("A", "M", "F", "O") else "A"
                        peso_min_kg_u = _opt_decimal_aprox_u("peso_min_kg")
                        peso_max_kg_u = _opt_decimal_aprox_u("peso_max_kg")
                        try:
                            cur.execute(
                                """
                                UPDATE eventos_competicoes_categorias_aprox
                                SET nome = %s, ano_nasc_min = %s, ano_nasc_max = %s,
                                    genero_aprox = %s, peso_min_kg = %s, peso_max_kg = %s
                                WHERE id = %s AND evento_id = %s
                                """,
                                (
                                    nome_up,
                                    ano_nasc_min_u,
                                    ano_nasc_max_u,
                                    genero_aprox_u,
                                    peso_min_kg_u,
                                    peso_max_kg_u,
                                    update_id,
                                    evento_id,
                                ),
                            )
                        except Exception:
                            cur.execute(
                                """
                                UPDATE eventos_competicoes_categorias_aprox
                                SET nome = %s
                                WHERE id = %s AND evento_id = %s
                                """,
                                (nome_up, update_id, evento_id),
                            )
                        # Se o nome da faixa mudou, refletir nas lutas já geradas deste evento.
                        if nome_antigo and nome_antigo != nome_up:
                            try:
                                cur.execute(
                                    """
                                    UPDATE judo_lutas
                                    SET categoria_nome = %s
                                    WHERE evento_id = %s AND categoria_nome = %s
                                    """,
                                    (nome_up, evento_id, nome_antigo),
                                )
                            except Exception:
                                pass
                        n_upd_edit, n_sem_edit = _recalcular_todas_inscricoes_categorias_aprox(cur, evento_id)
                        conn.commit()
                        flash("Faixa atualizada.", "success")
                        flash(
                            f"Propagação automática concluída: {n_upd_edit} inscrição(ões) recalculada(s), {n_sem_edit} sem categoria.",
                            "info" if n_sem_edit > 0 else "success",
                        )
                _k_apx_u = {}
                if (request.args.get("embed") or request.form.get("embed") or "").strip().lower() in (
                    "1",
                    "true",
                    "yes",
                ):
                    _k_apx_u["embed"] = 1
                return redirect(
                    url_for("eventos_competicoes.evento_categorias_aproximacao", evento_id=evento_id, **_k_apx_u)
                )

            nome = (request.form.get("nome") or "").strip()
            if nome:

                def _opt_int_aprox(k):
                    v = (request.form.get(k) or "").strip()
                    if not v:
                        return None
                    try:
                        return int(v)
                    except ValueError:
                        return None

                def _opt_decimal_aprox(k):
                    v = (request.form.get(k) or "").strip().replace(",", ".")
                    if not v:
                        return None
                    try:
                        return float(v)
                    except ValueError:
                        return None

                ano_nasc_min = _opt_int_aprox("ano_nasc_min")
                ano_nasc_max = _opt_int_aprox("ano_nasc_max")
                ga = (request.form.get("genero_aprox") or "A").strip().upper()[:1]
                genero_aprox = ga if ga in ("A", "M", "F", "O") else "A"
                peso_min_kg = _opt_decimal_aprox("peso_min_kg")
                peso_max_kg = _opt_decimal_aprox("peso_max_kg")
                cur.execute(
                    "SELECT COALESCE(MAX(ordem), 0) + 1 AS nx FROM eventos_competicoes_categorias_aprox WHERE evento_id = %s",
                    (evento_id,),
                )
                nx = cur.fetchone()
                ordem = int(nx["nx"]) if nx and nx.get("nx") is not None else 1
                try:
                    cur.execute(
                        """
                        INSERT INTO eventos_competicoes_categorias_aprox
                        (evento_id, nome, ordem, ano_nasc_min, ano_nasc_max, genero_aprox, peso_min_kg, peso_max_kg)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            evento_id,
                            nome,
                            ordem,
                            ano_nasc_min,
                            ano_nasc_max,
                            genero_aprox,
                            peso_min_kg,
                            peso_max_kg,
                        ),
                    )
                except Exception:
                    cur.execute(
                        """
                        INSERT INTO eventos_competicoes_categorias_aprox (evento_id, nome, ordem)
                        VALUES (%s, %s, %s)
                        """,
                        (evento_id, nome, ordem),
                    )
                n_upd_add, n_sem_add = _recalcular_todas_inscricoes_categorias_aprox(cur, evento_id)
                conn.commit()
                flash("Categoria adicionada.", "success")
                flash(
                    f"Inscrições recalculadas automaticamente: {n_upd_add} atualizada(s), {n_sem_add} sem categoria.",
                    "info" if n_sem_add > 0 else "success",
                )
            _k_apx2 = {}
            if (request.args.get("embed") or request.form.get("embed") or "").strip().lower() in (
                "1",
                "true",
                "yes",
            ):
                _k_apx2["embed"] = 1
            return redirect(
                url_for("eventos_competicoes.evento_categorias_aproximacao", evento_id=evento_id, **_k_apx2)
            )

        try:
            cur.execute(
                """
                SELECT id, nome, ordem, ano_nasc_min, ano_nasc_max, genero_aprox, peso_min_kg, peso_max_kg
                FROM eventos_competicoes_categorias_aprox
                WHERE evento_id = %s
                ORDER BY ordem ASC, id ASC
                """,
                (evento_id,),
            )
            categorias = cur.fetchall()
        except Exception:
            try:
                cur.execute(
                    """
                    SELECT id, nome, ordem
                    FROM eventos_competicoes_categorias_aprox
                    WHERE evento_id = %s
                    ORDER BY ordem ASC, id ASC
                    """,
                    (evento_id,),
                )
                categorias = cur.fetchall()
            except Exception:
                categorias = []

        cur.execute(
            "SELECT COUNT(*) AS n FROM eventos_competicoes_inscricoes WHERE evento_id = %s",
            (evento_id,),
        )
        _nr = cur.fetchone()
        num_inscricoes = int(_nr["n"]) if _nr and _nr.get("n") is not None else 0

        return render_template(
            "eventos_competicoes/categorias_aproximacao.html",
            evento=evento,
            categorias=categorias,
            num_inscricoes=num_inscricoes,
            back_url=_back_por_tipo_e_modo(evento_id, evento.get("tipo"), cur=cur),
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/recalcular-categorias-aproximacao", methods=["POST"])
@login_required
def recalcular_categorias_aproximacao(evento_id):
    """Reaplica faixas por aproximação a todas as inscrições (útil após criar/editar categorias)."""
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
                SELECT id, tipo, categorias_modo
                FROM eventos_competicoes
                WHERE id = %s AND id_associacao = %s
                """,
                (evento_id, id_assoc),
            )
        except Exception:
            cur.execute(
                "SELECT id, tipo FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
                (evento_id, id_assoc),
            )
        evento = cur.fetchone()
        if not evento:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        if "categorias_modo" not in evento:
            evento["categorias_modo"] = "padrao"
        if evento.get("tipo") != "competicao":
            flash("Apenas competições usam categorias por aproximação.", "warning")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))
        if _as_texto_mysql(evento.get("categorias_modo")) != "aproximacao":
            flash("Ative «Categorias por aproximação» na edição da competição para usar esta ação.", "info")
            return redirect(url_for("eventos_competicoes.editar", evento_id=evento_id))

        cur.execute(
            "SELECT COUNT(*) AS n FROM eventos_competicoes_categorias_aprox WHERE evento_id = %s",
            (evento_id,),
        )
        n_faixas_evt = int((cur.fetchone() or {}).get("n") or 0)

        n_upd, n_sem = _recalcular_todas_inscricoes_categorias_aprox(cur, evento_id)
        conn.commit()
        msg = (
            f"Recálculo concluído: {n_upd} inscrição(ões) atualizadas no banco. "
            f"{n_sem} inscrição(ões) ficaram sem categoria "
            f"(falta data/sexo/peso válidos ou nenhuma faixa compatível)."
        )
        if n_faixas_evt == 0:
            msg += " Não há faixas cadastradas neste evento — inclua-as em «Categorias por aproximação»."
        elif n_sem > 0:
            msg += " Revise ano de nascimento, peso (kg), sexo (M/F/O) nas inscrições e as regras de cada faixa."
        flash(msg, "success" if n_sem == 0 else "warning")
    except Exception:
        conn.rollback()
        current_app.logger.exception("recalcular_categorias_aproximacao evento_id=%s", evento_id)
        flash("Não foi possível recalcular as categorias. Tente novamente.", "danger")
    finally:
        cur.close()
        conn.close()

    retorno = (request.form.get("retorno") or "").strip().lower()
    agr = (request.form.get("agrupamento_retorno") or "academia").strip()
    if agr not in ("academia", "categoria"):
        agr = "academia"
    if retorno == "consolidar":
        return redirect(url_for("eventos_competicoes.consolidar", evento_id=evento_id, agrupamento=agr))
    if retorno == "chaves":
        _k_ch = {}
        if (request.args.get("embed") or request.form.get("embed") or "").strip().lower() in ("1", "true", "yes"):
            _k_ch["embed"] = 1
        return redirect(url_for("competicoes.chaves_evento", evento_id=evento_id, **_k_ch))
    _k_re = {}
    if (request.args.get("embed") or request.form.get("embed") or "").strip().lower() in ("1", "true", "yes"):
        _k_re["embed"] = 1
    return redirect(url_for("eventos_competicoes.evento_categorias_aproximacao", evento_id=evento_id, **_k_re))
