"""Painel do aluno: associação, solicitações e visitas a outras academias.
Mesmo blueprint (painel_aluno)."""
from flask import render_template, redirect, url_for, flash, request, current_app
from flask_login import login_required
from config import get_db_connection
from datetime import datetime, date
from utils.acesso_academia import sql_papel_na_academia as _papel_acad

from .painel import (  # noqa: F401  (compartilhado com painel.py)
    _aluno_required, bp_painel_aluno,
)


@bp_painel_aluno.route("/associacao")
@login_required
@_aluno_required
def associacao(aluno):
    """Exibe as academias da associação à qual o aluno pertence."""
    from utils.contexto_logo import buscar_logo_url

    academias = []
    associacao_nome = None
    associacao_endereco = None
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        id_academia_aluno = aluno.get("id_academia")
        if not id_academia_aluno:
            cur.close()
            conn.close()
            return render_template(
                "painel_aluno/associacao.html",
                academias=[],
                associacao_nome=None,
                associacao_endereco=None,
                aluno=aluno,
            )

        cur.execute("SELECT id_associacao FROM academias WHERE id = %s", (id_academia_aluno,))
        row = cur.fetchone()
        id_associacao = row.get("id_associacao") if row else None

        if not id_associacao:
            cur.close()
            conn.close()
            return render_template(
                "painel_aluno/associacao.html",
                academias=[],
                associacao_nome=None,
                associacao_endereco=None,
                aluno=aluno,
            )

        cur.execute("""
            SELECT nome, cep, rua, numero, complemento, bairro, cidade, uf
            FROM associacoes WHERE id = %s
        """, (id_associacao,))
        assoc = cur.fetchone()
        associacao_nome = assoc.get("nome") if assoc else None
        if assoc:
            partes_endereco = []
            if assoc.get("rua"):
                partes_endereco.append(assoc["rua"])
                if assoc.get("numero"):
                    partes_endereco.append(f"nº {assoc['numero']}")
            if assoc.get("bairro"):
                partes_endereco.append(assoc["bairro"])
            if assoc.get("cidade"):
                partes_endereco.append(assoc["cidade"])
            if assoc.get("uf"):
                partes_endereco.append(assoc["uf"])
            if assoc.get("cep"):
                partes_endereco.append(f"CEP: {assoc['cep']}")
            associacao_endereco = ", ".join(partes_endereco) if partes_endereco else None

        cur.execute("""
            SELECT a.id, a.nome, a.cidade, a.uf, a.email, a.telefone,
                   a.cep, a.rua, a.numero, a.complemento, a.bairro
            FROM academias a
            WHERE a.id_associacao = %s AND a.id != %s
            ORDER BY a.nome
        """, (id_associacao, id_academia_aluno))
        academias = cur.fetchall()
        
        # Buscar gestor/professor responsável de cada academia
        for acad in academias:
            try:
                # Primeiro tentar buscar por gestor_academia
                cur.execute(f"""
                    SELECT u.nome, u.email
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    INNER JOIN roles_usuario ru ON ru.usuario_id = u.id {_papel_acad()}
                    INNER JOIN roles r ON r.id = ru.role_id
                    WHERE ua.academia_id = %s 
                      AND (
                        r.chave = 'gestor_academia'
                        OR r.nome = 'Gestor Academia'
                        OR LOWER(REPLACE(r.nome, ' ', '_')) = 'gestor_academia'
                      )
                      AND COALESCE(u.ativo, 1) = 1
                    LIMIT 1
                """, (acad["id"],))
                gestor = cur.fetchone()
                
                # Se não encontrou gestor, buscar professor
                if not gestor:
                    cur.execute(f"""
                        SELECT u.nome, u.email
                        FROM usuarios u
                        INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                        INNER JOIN roles_usuario ru ON ru.usuario_id = u.id {_papel_acad()}
                        INNER JOIN roles r ON r.id = ru.role_id
                        WHERE ua.academia_id = %s 
                          AND (
                            r.chave = 'professor'
                            OR r.nome = 'Professor'
                            OR LOWER(REPLACE(r.nome, ' ', '_')) = 'professor'
                          )
                          AND COALESCE(u.ativo, 1) = 1
                        LIMIT 1
                    """, (acad["id"],))
                    gestor = cur.fetchone()
                
                # Se ainda não encontrou, tentar buscar da tabela professores vinculada à academia
                if not gestor:
                    cur.execute("""
                        SELECT p.nome, p.email
                        FROM professores p
                        WHERE p.id_academia = %s 
                          AND COALESCE(p.ativo, 1) = 1
                        ORDER BY p.id DESC
                        LIMIT 1
                    """, (acad["id"],))
                    prof_row = cur.fetchone()
                    if prof_row:
                        gestor = {"nome": prof_row.get("nome"), "email": prof_row.get("email")}
            except Exception as e:
                current_app.logger.warning(f"Erro ao buscar gestor da academia {acad['id']}: {e}", exc_info=True)
                gestor = None
            acad["gestor_nome"] = gestor.get("nome") if gestor else None
            acad["gestor_email"] = gestor.get("email") if gestor else None
            
            # Buscar turmas da academia com dias e horários
            try:
                cur.execute("""
                    SELECT t.TurmaID, t.Nome, t.hora_inicio, t.hora_fim, t.dias_semana, 
                           t.IdadeMin, t.IdadeMax, t.Classificacao
                    FROM turmas t
                    WHERE t.id_academia = %s
                    ORDER BY t.Nome
                """, (acad["id"],))
                turmas = cur.fetchall()
                # Formatar horários e dias
                turmas_formatadas = []
                dias_map = {'0': 'Dom', '1': 'Seg', '2': 'Ter', '3': 'Qua', '4': 'Qui', '5': 'Sex', '6': 'Sáb'}
                
                for turma in turmas:
                    hora_inicio = turma.get("hora_inicio")
                    hora_fim = turma.get("hora_fim")
                    dias_semana = turma.get("dias_semana")
                    
                    horario_str = ""
                    if hora_inicio:
                        if hasattr(hora_inicio, "strftime"):
                            horario_str = hora_inicio.strftime("%H:%M")
                        else:
                            horario_str = str(hora_inicio)[:5]
                        if hora_fim:
                            if hasattr(hora_fim, "strftime"):
                                horario_str += f" às {hora_fim.strftime('%H:%M')}"
                            else:
                                horario_str += f" às {str(hora_fim)[:5]}"
                    
                    # Converter dias da semana de números para nomes
                    dias_formatados = ""
                    if dias_semana:
                        dias_list = [d.strip() for d in str(dias_semana).split(',') if d.strip()]
                        dias_nomes = [dias_map.get(d, d) for d in dias_list]
                        dias_formatados = ", ".join(dias_nomes)
                    
                    # Formatar faixa etária
                    idade_min = turma.get("IdadeMin")
                    idade_max = turma.get("IdadeMax")
                    # Converter para int se não for None, permitindo 0
                    if idade_min is not None:
                        try:
                            idade_min = int(idade_min)
                        except (ValueError, TypeError):
                            idade_min = None
                    if idade_max is not None:
                        try:
                            idade_max = int(idade_max)
                        except (ValueError, TypeError):
                            idade_max = None
                    
                    faixa_etaria = ""
                    if idade_min is not None and idade_max is not None:
                        faixa_etaria = f"{idade_min} a {idade_max} anos"
                    elif idade_min is not None:
                        faixa_etaria = f"A partir de {idade_min} anos"
                    elif idade_max is not None:
                        faixa_etaria = f"Até {idade_max} anos"
                    
                    classificacao = turma.get("Classificacao")
                    classificacao = classificacao.strip() if classificacao and isinstance(classificacao, str) else (classificacao if classificacao else None)
                    
                    turma_info = {
                        "nome": turma.get("Nome"),
                        "horario": horario_str,
                        "dias": dias_formatados or dias_semana or "",
                        "idade_min": idade_min,
                        "idade_max": idade_max,
                        "faixa_etaria": faixa_etaria,
                        "classificacao": classificacao
                    }
                    turmas_formatadas.append(turma_info)
                acad["turmas"] = turmas_formatadas
            except Exception as e:
                try:
                    current_app.logger.warning(f"Erro ao buscar turmas da academia {acad['id']}: {e}")
                except:
                    pass
                acad["turmas"] = []
            
            # Formatar endereço da academia
            partes_endereco = []
            if acad.get("rua"):
                partes_endereco.append(acad["rua"])
                if acad.get("numero"):
                    partes_endereco.append(f"nº {acad['numero']}")
            if acad.get("bairro"):
                partes_endereco.append(acad["bairro"])
            # Sempre incluir cidade e UF se disponíveis
            cidade_uf = []
            if acad.get("cidade"):
                cidade_uf.append(acad["cidade"])
            if acad.get("uf"):
                cidade_uf.append(acad["uf"])
            if cidade_uf:
                partes_endereco.append(" - ".join(cidade_uf))
            if acad.get("cep"):
                partes_endereco.append(f"CEP: {acad['cep']}")
            acad["endereco_completo"] = ", ".join(partes_endereco) if partes_endereco else None
        
        # Buscar solicitações de visita para cada academia
        solicitacoes_por_academia = {}
        try:
            aluno_id = aluno.get("id")
            if aluno_id:
                cur.execute("""
                    SELECT s.*, 
                           ac_dest.nome AS academia_destino_nome,
                           ac_orig.nome AS academia_origem_nome,
                           t.Nome AS turma_nome,
                           t.hora_inicio, t.hora_fim, t.dias_semana
                    FROM solicitacoes_aprovacao s
                    INNER JOIN academias ac_dest ON ac_dest.id = s.academia_destino_id
                    INNER JOIN academias ac_orig ON ac_orig.id = s.academia_origem_id
                    LEFT JOIN turmas t ON t.TurmaID = s.turma_id
                    WHERE s.aluno_id = %s AND s.tipo = 'visita'
                    ORDER BY s.criado_em DESC
                """, (aluno_id,))
                solicitacoes = cur.fetchall()
            else:
                solicitacoes = []
            
            for sol in solicitacoes:
                acad_id = sol["academia_destino_id"]
                if acad_id not in solicitacoes_por_academia:
                    solicitacoes_por_academia[acad_id] = []
                # Formatar hora
                if sol.get("hora_inicio"):
                    hi = sol["hora_inicio"]
                    sol["hora_inicio_str"] = hi.strftime("%H:%M") if hasattr(hi, "strftime") else str(hi)[:5]
                if sol.get("hora_fim"):
                    hf = sol["hora_fim"]
                    sol["hora_fim_str"] = hf.strftime("%H:%M") if hasattr(hf, "strftime") else str(hf)[:5]
                # Formatar data
                if sol.get("data_visita"):
                    dv = sol["data_visita"]
                    sol["data_visita_formatada"] = dv.strftime("%d/%m/%Y") if hasattr(dv, "strftime") else str(dv)
                solicitacoes_por_academia[acad_id].append(sol)
        except Exception as e:
            try:
                current_app.logger.warning(f"Erro ao buscar solicitações: {e}")
            except:
                pass
        
        for acad in academias:
            try:
                acad["logo_url"] = buscar_logo_url("academia", acad["id"])
            except:
                acad["logo_url"] = None
            # Garantir que solicitacoes sempre seja uma lista
            acad["solicitacoes"] = solicitacoes_por_academia.get(acad["id"], []) or []
    except Exception as e:
        try:
            import traceback
            current_app.logger.error(f"Erro na função associacao: {e}", exc_info=True)
            current_app.logger.error(traceback.format_exc())
        except:
            import traceback
            print(f"Erro na função associacao: {e}")
            print(traceback.format_exc())
        # Garantir que variáveis estão definidas mesmo em caso de erro
        if associacao_endereco is None:
            associacao_endereco = None
        if associacao_nome is None:
            associacao_nome = None
        if not isinstance(academias, list):
            academias = []
        # Garantir que cada academia tem solicitacoes e logo_url
        if isinstance(academias, list):
            for acad in academias:
                if not isinstance(acad, dict):
                    continue
                if "solicitacoes" not in acad:
                    acad["solicitacoes"] = []
                if "logo_url" not in acad:
                    acad["logo_url"] = None
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

    return render_template(
        "painel_aluno/associacao.html",
        academias=academias,
        associacao_nome=associacao_nome,
        associacao_endereco=associacao_endereco,
        aluno=aluno,
    )


@bp_painel_aluno.route("/associacao/solicitacoes/<int:academia_destino_id>")
@login_required
@_aluno_required
def solicitacoes_academia(aluno, academia_destino_id):
    """Exibe todas as solicitações de visita para uma academia específica."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Buscar dados da academia destino
        cur.execute("""
            SELECT a.*, ass.nome AS associacao_nome, ass.cep AS ass_cep, ass.rua AS ass_rua,
                   ass.numero AS ass_numero, ass.complemento AS ass_complemento,
                   ass.bairro AS ass_bairro, ass.cidade AS ass_cidade, ass.uf AS ass_uf
            FROM academias a
            INNER JOIN associacoes ass ON ass.id = a.id_associacao
            WHERE a.id = %s
        """, (academia_destino_id,))
        academia = cur.fetchone()
        
        if not academia:
            flash("Academia não encontrada.", "danger")
            return redirect(url_for("painel_aluno.associacao"))
        
        # Buscar gestor/professor responsável da academia destino
        try:
            cur.execute(f"""
                SELECT u.nome, u.email
                FROM usuarios u
                INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                INNER JOIN roles_usuario ru ON ru.usuario_id = u.id {_papel_acad()}
                INNER JOIN roles r ON r.id = ru.role_id
                WHERE ua.academia_id = %s 
                  AND (
                    r.chave IN ('gestor_academia', 'professor')
                    OR r.nome IN ('Gestor Academia', 'Professor')
                  )
                  AND u.ativo = 1
                ORDER BY CASE 
                    WHEN r.chave = 'gestor_academia' OR r.nome = 'Gestor Academia' THEN 1 
                    WHEN r.chave = 'professor' OR r.nome = 'Professor' THEN 2 
                    ELSE 3 
                END
                LIMIT 1
            """, (academia_destino_id,))
            gestor_destino = cur.fetchone()
        except Exception as e:
            current_app.logger.warning(f"Erro ao buscar gestor destino: {e}")
            gestor_destino = None
        
        # Buscar gestor/professor responsável da academia origem
        id_academia_aluno = aluno.get("id_academia")
        gestor_origem = None
        if id_academia_aluno:
            try:
                cur.execute(f"""
                    SELECT u.nome, u.email
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    INNER JOIN roles_usuario ru ON ru.usuario_id = u.id {_papel_acad()}
                    INNER JOIN roles r ON r.id = ru.role_id
                    WHERE ua.academia_id = %s 
                      AND (
                        r.chave IN ('gestor_academia', 'professor')
                        OR r.nome IN ('Gestor Academia', 'Professor')
                      )
                      AND u.ativo = 1
                    ORDER BY CASE 
                        WHEN r.chave = 'gestor_academia' OR r.nome = 'Gestor Academia' THEN 1 
                        WHEN r.chave = 'professor' OR r.nome = 'Professor' THEN 2 
                        ELSE 3 
                    END
                    LIMIT 1
                """, (id_academia_aluno,))
                gestor_origem = cur.fetchone()
            except Exception as e:
                current_app.logger.warning(f"Erro ao buscar gestor origem: {e}")
                gestor_origem = None
        
        # Buscar todas as solicitações para esta academia
        cur.execute("""
            SELECT s.*, 
                   ac_dest.nome AS academia_destino_nome,
                   ac_orig.nome AS academia_origem_nome,
                   t.Nome AS turma_nome,
                   t.hora_inicio, t.hora_fim, t.dias_semana
            FROM solicitacoes_aprovacao s
            INNER JOIN academias ac_dest ON ac_dest.id = s.academia_destino_id
            INNER JOIN academias ac_orig ON ac_orig.id = s.academia_origem_id
            LEFT JOIN turmas t ON t.TurmaID = s.turma_id
            WHERE s.aluno_id = %s AND s.academia_destino_id = %s AND s.tipo = 'visita'
            ORDER BY s.criado_em DESC
        """, (aluno["id"], academia_destino_id))
        solicitacoes = cur.fetchall()
        
        # Formatar dados das solicitações e verificar presença/falta
        aluno_id = aluno.get("id")
        for sol in solicitacoes:
            if sol.get("hora_inicio"):
                hi = sol["hora_inicio"]
                sol["hora_inicio_str"] = hi.strftime("%H:%M") if hasattr(hi, "strftime") else str(hi)[:5]
            if sol.get("hora_fim"):
                hf = sol["hora_fim"]
                sol["hora_fim_str"] = hf.strftime("%H:%M") if hasattr(hf, "strftime") else str(hf)[:5]
            if sol.get("data_visita"):
                dv = sol["data_visita"]
                sol["data_visita_formatada"] = dv.strftime("%d/%m/%Y") if hasattr(dv, "strftime") else str(dv)
            
            # Verificar presença/falta na chamada para esta data
            sol["status_presenca"] = None  # None = não registrado, True = presente, False = faltou
            if sol.get("data_visita") and aluno_id and sol.get("status") == "aprovado_destino":
                try:
                    from datetime import date as date_class
                    data_visita = sol["data_visita"]
                    if hasattr(data_visita, "date"):
                        data_visita_date = data_visita.date()
                    elif isinstance(data_visita, date_class):
                        data_visita_date = data_visita
                    elif isinstance(data_visita, str):
                        from datetime import datetime as dt
                        data_visita_date = dt.strptime(data_visita[:10], "%Y-%m-%d").date()
                    else:
                        data_visita_date = None
                    
                    # Só verificar presença se a data já passou
                    hoje = date_class.today()
                    if data_visita_date and data_visita_date <= hoje:
                        # Buscar presença na turma da visita
                        turma_id_visita = sol.get("turma_id")
                        if turma_id_visita:
                            cur.execute("""
                                SELECT presente 
                                FROM presencas 
                                WHERE aluno_id = %s 
                                  AND data_presenca = %s 
                                  AND turma_id = %s
                                LIMIT 1
                            """, (aluno_id, data_visita_date, turma_id_visita))
                            presenca_row = cur.fetchone()
                            if presenca_row is not None:
                                sol["status_presenca"] = bool(presenca_row.get("presente"))
                except Exception as e:
                    try:
                        current_app.logger.warning(f"Erro ao verificar presença para solicitação {sol.get('id')}: {e}")
                    except:
                        pass
                    sol["status_presenca"] = None
        
        # Formatar endereço da academia destino
        partes_endereco = []
        if academia.get("rua"):
            partes_endereco.append(academia["rua"])
            if academia.get("numero"):
                partes_endereco.append(f"nº {academia['numero']}")
        if academia.get("bairro"):
            partes_endereco.append(academia["bairro"])
        # Sempre incluir cidade e UF se disponíveis
        cidade_uf = []
        if academia.get("cidade"):
            cidade_uf.append(academia["cidade"])
        if academia.get("uf"):
            cidade_uf.append(academia["uf"])
        if cidade_uf:
            partes_endereco.append(" - ".join(cidade_uf))
        if academia.get("cep"):
            partes_endereco.append(f"CEP: {academia['cep']}")
        academia["endereco_completo"] = ", ".join(partes_endereco) if partes_endereco else None
        
        # Formatar endereço da associação
        partes_endereco_assoc = []
        if academia.get("ass_rua"):
            partes_endereco_assoc.append(academia["ass_rua"])
            if academia.get("ass_numero"):
                partes_endereco_assoc.append(f"nº {academia['ass_numero']}")
        if academia.get("ass_bairro"):
            partes_endereco_assoc.append(academia["ass_bairro"])
        cidade_uf_assoc = []
        if academia.get("ass_cidade"):
            cidade_uf_assoc.append(academia["ass_cidade"])
        if academia.get("ass_uf"):
            cidade_uf_assoc.append(academia["ass_uf"])
        if cidade_uf_assoc:
            partes_endereco_assoc.append(" - ".join(cidade_uf_assoc))
        if academia.get("ass_cep"):
            partes_endereco_assoc.append(f"CEP: {academia['ass_cep']}")
        associacao_endereco = ", ".join(partes_endereco_assoc) if partes_endereco_assoc else None
        
    except Exception as e:
        current_app.logger.error(f"Erro ao buscar solicitações: {e}", exc_info=True)
        flash("Erro ao carregar solicitações.", "danger")
        if cur:
            cur.close()
        if conn:
            conn.close()
        return redirect(url_for("painel_aluno.associacao"))
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()
    
    return render_template(
        "painel_aluno/solicitacoes_academia.html",
        academia=academia,
        associacao_endereco=associacao_endereco,
        gestor_destino=gestor_destino,
        gestor_origem=gestor_origem,
        solicitacoes=solicitacoes,
        aluno=aluno,
    )


@bp_painel_aluno.route("/associacao/solicitar-visita/<int:academia_destino_id>", methods=["GET", "POST"])
@login_required
@_aluno_required
def solicitar_visita(aluno, academia_destino_id):
    """Formulário para escolher turma e data, e cria solicitação de visita."""
    id_academia_aluno = aluno.get("id_academia")
    if not id_academia_aluno:
        flash("Sua academia não está definida.", "danger")
        return redirect(url_for("painel_aluno.associacao"))
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id_associacao FROM academias WHERE id = %s", (id_academia_aluno,))
    row = cur.fetchone()
    id_associacao = row.get("id_associacao") if row else None
    if not id_associacao:
        cur.close()
        conn.close()
        flash("Sua academia não está vinculada a uma associação.", "danger")
        return redirect(url_for("painel_aluno.associacao"))
    cur.execute(
        "SELECT id, nome FROM academias WHERE id = %s AND id_associacao = %s",
        (academia_destino_id, id_associacao),
    )
    academia_destino = cur.fetchone()
    if not academia_destino:
        cur.close()
        conn.close()
        flash("Academia não encontrada ou não pertence à mesma associação.", "danger")
        return redirect(url_for("painel_aluno.associacao"))
    # Não bloqueia mais - permite múltiplas solicitações para datas diferentes
    try:
        cur.execute(
            "SELECT TurmaID, Nome, dias_semana, hora_inicio, hora_fim FROM turmas WHERE id_academia = %s ORDER BY Nome",
            (academia_destino_id,),
        )
    except Exception:
        cur.execute(
            "SELECT TurmaID, Nome FROM turmas WHERE id_academia = %s ORDER BY Nome",
            (academia_destino_id,),
        )
    turmas = cur.fetchall()
    for t in turmas:
        hi = t.get("hora_inicio")
        hf = t.get("hora_fim")
        t["hora_inicio_str"] = hi.strftime("%H:%M") if hi and hasattr(hi, "strftime") else (str(hi)[:5] if hi else "")
        t["hora_fim_str"] = hf.strftime("%H:%M") if hf and hasattr(hf, "strftime") else (str(hf)[:5] if hf else "")
        dias_nomes = {'0':'Dom','1':'Seg','2':'Ter','3':'Qua','4':'Qui','5':'Sex','6':'Sáb'}
        ds = (t.get("dias_semana") or "").strip()
        t["dias_display"] = "/".join(dias_nomes.get(d.strip(),'') for d in ds.split(',') if d.strip()) if ds else ""

    if request.method == "POST":
        turma_id = request.form.get("turma_id", type=int)
        datas_visita_str = request.form.get("datas_visita", "").strip()
        
        if not turma_id or not datas_visita_str:
            flash("Selecione a turma e pelo menos uma data da visita.", "danger")
            cur.close()
            conn.close()
            return render_template(
                "painel_aluno/solicitar_visita_form.html",
                academia_destino=academia_destino,
                turmas=turmas,
                aluno=aluno,
                min_data=date.today().strftime("%Y-%m-%d"),
            )
        
        # Processar múltiplas datas (separadas por vírgula)
        from datetime import datetime
        datas_visita_list = []
        for data_str in datas_visita_str.split(","):
            data_str = data_str.strip()
            if data_str:
                try:
                    data_visita_dt = datetime.strptime(data_str, "%Y-%m-%d").date()
                    datas_visita_list.append(data_visita_dt)
                except (ValueError, TypeError):
                    continue
        
        if not datas_visita_list:
            flash("Nenhuma data válida selecionada.", "danger")
            cur.close()
            conn.close()
            return render_template(
                "painel_aluno/solicitar_visita_form.html",
                academia_destino=academia_destino,
                turmas=turmas,
                aluno=aluno,
                min_data=date.today().strftime("%Y-%m-%d"),
            )
        
        cur.execute(
            """SELECT TurmaID, dias_semana FROM turmas WHERE TurmaID = %s AND id_academia = %s""",
            (turma_id, academia_destino_id),
        )
        row_turma = cur.fetchone()
        if not row_turma:
            cur.close()
            conn.close()
            flash("Turma inválida.", "danger")
            return redirect(url_for("painel_aluno.associacao"))
        
        dias_semana = (row_turma.get("dias_semana") or "").strip()
        dias_list = [d.strip() for d in dias_semana.split(",") if d.strip()] if dias_semana else []
        
        # Validar cada data
        datas_validas = []
        datas_invalidas = []
        for data_visita_dt in datas_visita_list:
            if dias_semana:
                wd = data_visita_dt.weekday()
                dia_num = "0" if wd == 6 else str(wd + 1)
                if dia_num not in dias_list:
                    datas_invalidas.append(data_visita_dt.strftime("%d/%m/%Y"))
                    continue
            
            # Verificar se já existe solicitação para esta data específica
            cur.execute(
                """SELECT id FROM solicitacoes_aprovacao
                   WHERE aluno_id = %s AND academia_destino_id = %s AND tipo = 'visita'
                     AND data_visita = %s
                     AND status IN ('pendente_origem', 'pendente_destino', 'aprovado_destino')""",
                (aluno["id"], academia_destino_id, data_visita_dt),
            )
            if cur.fetchone():
                datas_invalidas.append(f"{data_visita_dt.strftime('%d/%m/%Y')} (já existe solicitação)")
                continue
            
            datas_validas.append(data_visita_dt)
        
        if datas_invalidas:
            flash(f"Algumas datas não puderam ser processadas: {', '.join(datas_invalidas)}", "warning")
        
        if not datas_validas:
            flash("Nenhuma data válida para criar solicitação.", "danger")
            cur.close()
            conn.close()
            return render_template(
                "painel_aluno/solicitar_visita_form.html",
                academia_destino=academia_destino,
                turmas=turmas,
                aluno=aluno,
                min_data=date.today().strftime("%Y-%m-%d"),
            )
        
        # Criar uma solicitação para cada data válida
        criadas = 0
        try:
            for data_visita_dt in datas_validas:
                cur.execute(
                    """INSERT INTO solicitacoes_aprovacao (tipo, aluno_id, academia_origem_id, academia_destino_id, status, turma_id, data_visita)
                       VALUES ('visita', %s, %s, %s, 'pendente_origem', %s, %s)""",
                    (aluno["id"], id_academia_aluno, academia_destino_id, turma_id, data_visita_dt),
                )
                criadas += 1
            conn.commit()
            if criadas == 1:
                flash("Solicitação enviada. Aguarde aprovação da sua academia e da academia de destino.", "success")
            else:
                flash(f"{criadas} solicitações enviadas. Aguarde aprovação da sua academia e da academia de destino.", "success")
        except Exception as e:
            conn.rollback()
            current_app.logger.error(f"Erro ao criar solicitações: {e}", exc_info=True)
            flash(f"Erro ao enviar solicitação: {e}", "danger")
        cur.close()
        conn.close()
        return redirect(url_for("painel_aluno.associacao"))

    cur.close()
    conn.close()
    return render_template(
        "painel_aluno/solicitar_visita_form.html",
        academia_destino=academia_destino,
        turmas=turmas,
        aluno=aluno,
        min_data=date.today().strftime("%Y-%m-%d"),
    )
