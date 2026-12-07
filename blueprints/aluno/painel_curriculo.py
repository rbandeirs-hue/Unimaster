"""Painel do aluno: currículo (tela e impressão) e simulações de graduação e categoria.
Mesmo blueprint (painel_aluno)."""
from flask import render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from datetime import datetime, date
from dateutil.relativedelta import relativedelta

from .painel import (  # noqa: F401  (compartilhado com painel.py)
    _aluno_required, _enriquecer_aluno_painel, bp_painel_aluno,
)


def _build_endereco_completo(aluno):
    """Monta o endereço completo para exibição no currículo."""
    partes = []
    rua = aluno.get("rua") or aluno.get("endereco") or ""
    numero = aluno.get("numero")
    if rua:
        partes.append(f"{rua}{', ' + str(numero) if numero else ''}")
    elif numero:
        partes.append(f"Nº {numero}")
    if aluno.get("complemento"):
        partes.append(str(aluno.get("complemento")))
    if aluno.get("bairro"):
        partes.append(str(aluno.get("bairro")))
    cidade = aluno.get("cidade") or ""
    estado = aluno.get("estado") or ""
    if cidade or estado:
        partes.append(f"{cidade}{' - ' + estado if estado else ''}".strip(" -"))
    cep = aluno.get("cep")
    if cep:
        cep_str = str(cep).replace("-", "").replace(".", "")[:8]
        partes.append(f"CEP {cep_str}")
    aluno["endereco_completo"] = ", ".join(p for p in partes if p) or None


def _formatar_carencia(meses, dias):
    """Formata carência em formato legível (anos, meses, dias).
    
    Converte meses e dias em anos quando apropriado:
    - Se tiver meses, usa apenas meses (não soma com dias, pois são equivalentes)
    - Se não tiver meses mas tiver dias, usa dias
    - 12 meses ou mais = X anos
    - Exemplo: 6 meses + 180 dias = 6 meses (não soma, pois são equivalentes)
    """
    if not meses and not dias:
        return "Sem carência"
    
    # Se tiver meses, usar apenas meses (não somar com dias)
    if meses > 0:
        # Converter meses em anos (12 meses = 1 ano)
        anos = meses // 12
        meses_finais = meses % 12
        
        partes = []
        if anos > 0:
            partes.append(f"{anos} {'ano' if anos == 1 else 'anos'}")
        if meses_finais > 0:
            partes.append(f"{meses_finais} {'mês' if meses_finais == 1 else 'meses'}")
        
        return " + ".join(partes) if partes else "Sem carência"
    
    # Se não tiver meses mas tiver dias, usar dias
    if dias > 0:
        # Converter dias para meses primeiro (30 dias = 1 mês)
        meses_totais = dias // 30
        dias_restantes = dias % 30
        
        # Converter meses em anos (12 meses = 1 ano)
        anos = meses_totais // 12
        meses_finais = meses_totais % 12
        
        partes = []
        if anos > 0:
            partes.append(f"{anos} {'ano' if anos == 1 else 'anos'}")
        if meses_finais > 0:
            partes.append(f"{meses_finais} {'mês' if meses_finais == 1 else 'meses'}")
        if dias_restantes > 0:
            partes.append(f"{dias_restantes} {'dia' if dias_restantes == 1 else 'dias'}")
        
        return " + ".join(partes) if partes else "Sem carência"
    
    return "Sem carência"


def _calcular_graduacao_prevista(aluno):
    """Calcula a linha do tempo de graduações previstas para o aluno baseado em faixas_judo com previsao=1."""
    if not aluno or not aluno.get("id"):
        return []
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    graduacoes_previstas = []
    
    try:
        # Buscar dados do aluno
        # Usar previsao_proximo_exame se disponível, senão usar ultimo_exame_faixa
        previsao_proximo_exame = aluno.get("previsao_proximo_exame")
        ultimo_exame = aluno.get("ultimo_exame_faixa")
        graduacao_atual_id = aluno.get("graduacao_id")
        # A previsão segue a tabela do judô (faixas_judo): parte da faixa de JUDÔ
        # do aluno, não da principal (que pode ser a de jiu-jitsu).
        from utils import graduacao_modalidade as grad_mod
        _fj = grad_mod.faixa_na_modalidade(cur, aluno["id"], grad_mod.id_modalidade_judo(cur) or 0)
        if _fj is not None:
            graduacao_atual_id = _fj.get("graduacao_id")
        data_nascimento = aluno.get("data_nascimento")
        
        # Determinar a data base para o cálculo
        # Se não houver previsao_proximo_exame informada, não calcular (retornar vazio)
        if not previsao_proximo_exame:
            return []
        
        # Usar previsao_proximo_exame como data base
        data_base_calculo = previsao_proximo_exame
        
        if not graduacao_atual_id:
            return []
        
        # Converter data_nascimento se for string
        if isinstance(data_nascimento, str):
            try:
                data_nascimento = datetime.strptime(data_nascimento[:10], "%Y-%m-%d").date()
            except:
                return []
        
        # Converter data_base_calculo se for string
        if isinstance(data_base_calculo, str):
            try:
                data_base_calculo = datetime.strptime(data_base_calculo[:10], "%Y-%m-%d").date()
            except:
                return []
        
        # Converter ultimo_exame se for string (para uso posterior se necessário)
        if isinstance(ultimo_exame, str):
            try:
                ultimo_exame = datetime.strptime(ultimo_exame[:10], "%Y-%m-%d").date()
            except:
                ultimo_exame = None
        
        # Buscar todas as faixas com previsao = 1, ordenadas por ID
        cur.execute("""
            SELECT ID, Faixa, Graduacao, Idade_Minima, Carencia_Meses, Carencia_Dias
            FROM faixas_judo
            WHERE previsao = 1
            ORDER BY ID
        """)
        faixas_previstas = cur.fetchall()
        
        if not faixas_previstas:
            return []
        
        # Encontrar a posição da faixa atual do aluno
        # Precisamos mapear graduacao_id para ID de faixas_judo
        # Vamos buscar a faixa atual na tabela graduacao e tentar encontrar correspondência
        cur.execute("SELECT faixa, graduacao FROM graduacao WHERE id = %s", (graduacao_atual_id,))
        faixa_atual_info = cur.fetchone()
        
        if not faixa_atual_info:
            return []
        
        # Encontrar o índice da faixa atual em faixas_judo
        indice_atual = -1
        faixa_atual_norm = faixa_atual_info.get("faixa", "").upper().strip()
        graduacao_atual_norm = faixa_atual_info.get("graduacao", "").upper().strip()
        
        # Normalizar removendo caracteres especiais, espaços extras e normalizando barras
        def normalizar_texto(texto):
            if not texto:
                return ""
            texto = texto.upper().strip()
            # Remover caracteres especiais e normalizar variações
            texto = texto.replace("°", "").replace("º", "").replace("ª", "").replace("°", "")
            texto = texto.replace("Û", "U").replace("Ü", "U").replace("Ù", "U")
            texto = texto.replace("Â", "A").replace("Ã", "A").replace("Á", "A")
            # Normalizar barras (remover espaços ao redor)
            texto = texto.replace(" / ", "/").replace(" /", "/").replace("/ ", "/")
            # Remover espaços múltiplos
            while "  " in texto:
                texto = texto.replace("  ", " ")
            return texto.strip()
        
        faixa_atual_norm = normalizar_texto(faixa_atual_norm)
        graduacao_atual_norm = normalizar_texto(graduacao_atual_norm)
        
        for i, fj in enumerate(faixas_previstas):
            fj_faixa_norm = normalizar_texto(fj.get("Faixa", ""))
            fj_graduacao_norm = normalizar_texto(fj.get("Graduacao", ""))
            
            # Comparar faixa e graduação (case-insensitive, normalizado)
            # Aceita match se faixa E graduação corresponderem
            faixa_match = fj_faixa_norm == faixa_atual_norm
            graduacao_match = fj_graduacao_norm == graduacao_atual_norm
            
            if faixa_match and graduacao_match:
                indice_atual = i
                break
        
        # Se não encontrou com match exato, tentar apenas por graduação (mais flexível)
        # Mas só aceitar se a faixa também fizer sentido
        if indice_atual == -1:
            for i, fj in enumerate(faixas_previstas):
                fj_faixa_norm = normalizar_texto(fj.get("Faixa", ""))
                fj_graduacao_norm = normalizar_texto(fj.get("Graduacao", ""))
                # Comparação mais flexível: verifica se as graduações são equivalentes
                # E se a faixa tem alguma relação (contém ou é contida)
                if fj_graduacao_norm == graduacao_atual_norm:
                    # Verificar se a faixa também corresponde (pelo menos parcialmente)
                    if faixa_atual_norm in fj_faixa_norm or fj_faixa_norm in faixa_atual_norm:
                        indice_atual = i
                        break
        
        # Se ainda não encontrou, tentar apenas por faixa (último recurso)
        # Mas só aceitar se a graduação também fizer sentido
        if indice_atual == -1:
            for i, fj in enumerate(faixas_previstas):
                fj_faixa_norm = normalizar_texto(fj.get("Faixa", ""))
                fj_graduacao_norm = normalizar_texto(fj.get("Graduacao", ""))
                # Comparação mais flexível: verifica se as faixas são equivalentes
                # E se a graduação tem alguma relação
                if fj_faixa_norm == faixa_atual_norm:
                    # Verificar se a graduação também corresponde (pelo menos parcialmente)
                    if graduacao_atual_norm in fj_graduacao_norm or fj_graduacao_norm in graduacao_atual_norm:
                        indice_atual = i
                        break
        
        # Se ainda não encontrou, retornar vazio (não há como calcular sem saber a posição atual)
        if indice_atual == -1:
            return []
        
        # Calcular graduações previstas começando da PRÓXIMA faixa após a atual
        # range(indice_atual + 1, ...) garante que começamos da próxima faixa
        hoje = date.today()
        
        # Debug: verificar se o índice está correto
        if indice_atual >= 0 and indice_atual < len(faixas_previstas):
            faixa_atual_debug = faixas_previstas[indice_atual]
            if indice_atual + 1 < len(faixas_previstas):
                proxima_faixa_debug = faixas_previstas[indice_atual + 1]
                # Log para debug (pode remover depois)
                from flask import current_app
                try:
                    current_app.logger.debug(f"Faixa atual encontrada: {faixa_atual_debug.get('Faixa')} {faixa_atual_debug.get('Graduacao')} (índice {indice_atual})")
                    current_app.logger.debug(f"Próxima faixa será: {proxima_faixa_debug.get('Faixa')} {proxima_faixa_debug.get('Graduacao')} (índice {indice_atual + 1})")
                except:
                    pass
        
        for i in range(indice_atual + 1, len(faixas_previstas)):
            faixa = faixas_previstas[i]
            
            # Obter carência e idade mínima da faixa
            carencia_meses = faixa.get("Carencia_Meses") or 0
            carencia_dias = faixa.get("Carencia_Dias") or 0
            idade_minima = faixa.get("Idade_Minima") or 0
            
            # Se é a primeira faixa após a atual, usar a data informada pelo usuário como data prevista
            if i == indice_atual + 1:
                # A data informada é a data da próxima graduação (primeira prevista)
                data_prevista = data_base_calculo
                
                # Verificar se precisa aguardar a idade mínima
                data_idade_minima = None
                if idade_minima > 0 and data_nascimento:
                    data_idade_minima = data_nascimento + relativedelta(years=idade_minima)
                    # Se a data informada é anterior à idade mínima, usar a data da idade mínima
                    if data_idade_minima and data_prevista < data_idade_minima:
                        data_prevista = data_idade_minima
                
                # Garantir que a data prevista seja sempre no futuro (maior ou igual a hoje)
                if data_prevista < hoje:
                    data_prevista = hoje
            else:
                # Para as faixas seguintes, calcular a partir da faixa anterior + carência
                # Determinar a data base (data prevista da faixa anterior)
                data_base_para_carencia = graduacoes_previstas[-1]["data_prevista"]
                
                # PASSO 1: Calcular quando o aluno terá a idade mínima necessária
                data_idade_minima = None
                if idade_minima > 0 and data_nascimento:
                    # Data em que o aluno completará a idade mínima
                    data_idade_minima = data_nascimento + relativedelta(years=idade_minima)
                
                # PASSO 2: Aplicar carência da faixa atual a partir da data base
                # Se tiver meses, usar meses (não somar com dias, pois são equivalentes)
                # Se não tiver meses mas tiver dias, usar dias
                data_apos_carencia = data_base_para_carencia
                if carencia_meses > 0:
                    data_apos_carencia = data_apos_carencia + relativedelta(months=carencia_meses)
                elif carencia_dias > 0:
                    data_apos_carencia = data_apos_carencia + relativedelta(days=carencia_dias)
                
                # PASSO 3: Verificar se precisa aguardar a idade mínima
                # A data prevista será a mais recente entre: data após carência e data da idade mínima
                if data_idade_minima:
                    data_prevista = max(data_apos_carencia, data_idade_minima)
                else:
                    data_prevista = data_apos_carencia
                
                # Garantir que a data prevista seja sempre no futuro (maior ou igual a hoje)
                if data_prevista < hoje:
                    data_prevista = hoje
            
            # Calcular idade do aluno na data prevista
            idade_prevista = None
            if data_nascimento:
                idade_prevista = (data_prevista.year - data_nascimento.year - 
                                ((data_prevista.month, data_prevista.day) < 
                                 (data_nascimento.month, data_nascimento.day)))
            
            # Verificar se atende idade mínima na data prevista
            atende_idade_minima = idade_prevista is not None and idade_prevista >= idade_minima if idade_minima > 0 else True
            
            # Calcular ano previsto
            ano_previsto = data_prevista.year
            
            # Formatar carência em formato legível
            carencia_formatada = _formatar_carencia(carencia_meses, carencia_dias)
            
            graduacoes_previstas.append({
                "faixa": faixa.get("Faixa", ""),
                "graduacao": faixa.get("Graduacao", ""),
                "nome_completo": f"{faixa.get('Faixa', '')} {faixa.get('Graduacao', '')}".strip(),
                "data_prevista": data_prevista,
                "data_prevista_formatada": str(data_prevista.year),
                "ano_previsto": ano_previsto,
                "idade_prevista": idade_prevista,
                "idade_minima": idade_minima,
                "atende_idade_minima": atende_idade_minima,
                "carencia_meses": carencia_meses,
                "carencia_dias": carencia_dias,
                "carencia_formatada": carencia_formatada,
            })
        
        return graduacoes_previstas
        
    except Exception as e:
        import traceback
        print(f"Erro ao calcular graduação prevista: {e}")
        traceback.print_exc()
        return []
    finally:
        cur.close()
        conn.close()


@bp_painel_aluno.route("/simular-graduacao-prevista", methods=["GET", "POST"])
@login_required
@_aluno_required
def simular_graduacao_prevista(aluno):
    """Simula e exibe graduações previstas baseado na data informada pelo usuário."""
    try:
        session["modo_painel"] = "aluno"
        _enriquecer_aluno_painel(aluno)
        from blueprints.aluno.alunos import enriquecer_aluno_para_modal
        enriquecer_aluno_para_modal(aluno)
        
        graduacoes_previstas = []
        previsao_proximo_exame = None
        
        if request.method == "POST":
            # Obter mês/ano informado pelo usuário
            previsao_mes_ano = request.form.get("previsao_mes_ano", "").strip()
            if previsao_mes_ano:
                try:
                    # Converter formato YYYY-MM para date (primeiro dia do mês)
                    previsao_proximo_exame = datetime.strptime(previsao_mes_ano + "-01", "%Y-%m-%d").date()
                except ValueError:
                    flash("Data inválida. Use o formato mês/ano.", "danger")
                    return redirect(url_for("painel_aluno.simular_graduacao_prevista"))
        
        # Não usar previsão do banco, só calcular se informado no formulário
        if not previsao_proximo_exame:
            graduacoes_previstas = []
            previsao_input = None
        else:
            # Criar cópia do aluno com a previsão para o cálculo
            aluno_calculo = aluno.copy()
            aluno_calculo["previsao_proximo_exame"] = previsao_proximo_exame
            
            # Calcular graduações previstas usando a data informada
            graduacoes_previstas = _calcular_graduacao_prevista(aluno_calculo)
            
            # Formatar previsão para exibição no formulário
            if isinstance(previsao_proximo_exame, date):
                previsao_input = previsao_proximo_exame.strftime("%Y-%m")
            else:
                try:
                    previsao_input = datetime.strptime(str(previsao_proximo_exame)[:10], "%Y-%m-%d").strftime("%Y-%m")
                except:
                    previsao_input = None
        
        return render_template(
            "painel_aluno/simular_graduacao_prevista.html",
            aluno=aluno,
            graduacoes_previstas=graduacoes_previstas,
            previsao_proximo_exame_input=previsao_input,
        )
    except Exception as e:
        from flask import current_app
        current_app.logger.error(f"Erro em simular_graduacao_prevista: {e}", exc_info=True)
        flash(f"Erro ao carregar página: {str(e)}", "danger")
        return redirect(url_for("painel_aluno.painel"))


@bp_painel_aluno.route("/simular-categorias", methods=["GET", "POST"])
@login_required
@_aluno_required
def simular_categorias(aluno):
    """Simula e exibe categorias disponíveis baseado em peso, data de nascimento e sexo."""
    try:
        session["modo_painel"] = "aluno"
        
        categorias_disponiveis = []
        peso = None
        data_nascimento = None
        sexo = None
        idade_calculada = None
        
        # Formatar data_nascimento do aluno para o template se não vier do POST
        aluno_data_nasc_str = None
        if aluno:
            try:
                aluno_data_nasc = aluno.get("data_nascimento")
                if aluno_data_nasc:
                    if isinstance(aluno_data_nasc, date):
                        aluno_data_nasc_str = aluno_data_nasc.strftime("%Y-%m-%d")
                    else:
                        aluno_data_nasc_str = str(aluno_data_nasc)[:10]
            except Exception:
                aluno_data_nasc_str = None
        
        if request.method == "POST":
            peso_str = request.form.get("peso", "").strip()
            data_nascimento = request.form.get("data_nascimento", "").strip()
            sexo = request.form.get("sexo", "").strip()
            
            if peso_str and data_nascimento and sexo:
                try:
                    peso = float(peso_str)
                    nasc = datetime.strptime(data_nascimento[:10], "%Y-%m-%d").date()
                    hoje = date.today()
                    idade_calculada = hoje.year - nasc.year
                    genero_upper = sexo.upper()
                    
                    if genero_upper in ("M", "F") and peso > 0:
                        conn = get_db_connection()
                        cur = conn.cursor(dictionary=True)
                        try:
                            # Mapear M/F para MASCULINO/FEMININO
                            genero_db = "MASCULINO" if genero_upper == "M" else "FEMININO" if genero_upper == "F" else genero_upper
                            cur.execute("""
                                SELECT id, genero, id_classe, categoria, nome_categoria, peso_min, peso_max, idade_min, idade_max, descricao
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
                            """, (genero_db, idade_calculada, idade_calculada, peso, peso))
                            categorias_disponiveis = cur.fetchall()
                        finally:
                            cur.close()
                            conn.close()
                except Exception as e:
                    flash(f"Erro ao calcular categorias: {e}", "danger")
        
        # Garantir que categorias_disponiveis seja sempre uma lista
        if categorias_disponiveis is None:
            categorias_disponiveis = []
        
        return render_template(
            "painel_aluno/simular_categorias.html",
            aluno=aluno,
            categorias_disponiveis=categorias_disponiveis,
            peso=peso,
            data_nascimento=data_nascimento or aluno_data_nasc_str,
            sexo=sexo,
            idade_calculada=idade_calculada,
        )
    except Exception as e:
        from flask import current_app
        current_app.logger.error(f"Erro em simular_categorias: {e}", exc_info=True)
        flash(f"Erro ao carregar página: {str(e)}", "danger")
        return redirect(url_for("painel_aluno.painel"))


@bp_painel_aluno.route("/curriculo", methods=["GET"])
@login_required
def curriculo():
    """Página Meu currículo: dados do cadastro do atleta."""
    if not (current_user.has_role("aluno") or current_user.has_role("admin")):
        flash("Acesso restrito aos alunos.", "danger")
        return redirect(url_for("painel.home"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("""
        SELECT a.*, t.Nome AS turma_nome, ac.nome AS academia_nome
        FROM alunos a
        LEFT JOIN turmas t ON t.TurmaID = a.TurmaID
        LEFT JOIN academias ac ON ac.id = a.id_academia
        WHERE a.usuario_id = %s
    """, (current_user.id,))
    aluno = cur.fetchone()
    if aluno:
        try:
            cur.execute("SELECT faixa, graduacao FROM graduacao WHERE id = %s", (aluno.get("graduacao_id"),))
            g = cur.fetchone()
            if g:
                aluno["faixa_nome"] = g.get("faixa")
                aluno["graduacao_nome"] = g.get("graduacao")
        except Exception:
            pass
        aluno.setdefault("faixa_nome", None)
        aluno.setdefault("graduacao_nome", None)
        try:
            from utils import graduacao_modalidade as grad_mod
            aluno["faixas_modalidade"] = grad_mod.faixas_por_modalidade(cur, [aluno["id"]]).get(aluno["id"], [])
        except Exception:
            aluno["faixas_modalidade"] = []
        aluno["email_curriculo"] = aluno.get("email") or getattr(current_user, "email", None)
        aluno["telefone_curriculo"] = aluno.get("telefone_celular") or aluno.get("telefone") or ""
        exame = aluno.get("ultimo_exame_faixa")
        if exame and hasattr(exame, "strftime"):
            aluno["ultimo_exame_faixa_formatada"] = exame.strftime("%d/%m/%Y")
        else:
            try:
                aluno["ultimo_exame_faixa_formatada"] = datetime.strptime(str(exame)[:10], "%Y-%m-%d").strftime("%d/%m/%Y") if exame else None
            except (ValueError, TypeError):
                aluno["ultimo_exame_faixa_formatada"] = str(exame) if exame else None
        _build_endereco_completo(aluno)
    if not aluno:
        cur.close()
        conn.close()
        flash("Nenhum aluno vinculado a este usuário.", "warning")
        return redirect(url_for("painel_aluno.painel"))

    tipo = (aluno.get("tipo_aluno") or "").strip().lower()
    aluno["classe_categoria"] = {"infantil": "Infantil", "juvenil": "Juvenil", "adulto": "Adulto"}.get(tipo, "")

    aluno["proxima_faixa"] = "—"
    try:
        cur.execute("SELECT id, faixa, graduacao FROM graduacao ORDER BY id")
        faixas = cur.fetchall()
        gid = aluno.get("graduacao_id")
        for i, f in enumerate(faixas):
            if f["id"] == gid and i + 1 < len(faixas):
                proxima = faixas[i + 1]
                aluno["proxima_faixa"] = f"{proxima.get('faixa', '')} {proxima.get('graduacao', '')}".strip() or "—"
                break
    except Exception:
        pass

    aluno["modalidades"] = []
    try:
        cur.execute("SELECT m.id, m.nome FROM modalidade m INNER JOIN aluno_modalidades am ON am.modalidade_id = m.id WHERE am.aluno_id = %s ORDER BY m.nome", (aluno["id"],))
        aluno["modalidades"] = cur.fetchall()
    except Exception:
        pass

    cur.close()
    conn.close()

    return render_template(
        "painel_aluno/curriculo.html",
        aluno=aluno,
    )


@bp_painel_aluno.route("/curriculo/impressao")
@login_required
def curriculo_impressao():
    """Página de impressão/PDF do currículo (sem sidebar, layout CV)."""
    if not (current_user.has_role("aluno") or current_user.has_role("admin")):
        flash("Acesso restrito.", "danger")
        return redirect(url_for("painel.home"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("""
        SELECT a.*, t.Nome AS turma_nome, ac.nome AS academia_nome
        FROM alunos a
        LEFT JOIN turmas t ON t.TurmaID = a.TurmaID
        LEFT JOIN academias ac ON ac.id = a.id_academia
        WHERE a.usuario_id = %s
    """, (current_user.id,))
    aluno = cur.fetchone()
    if not aluno:
        cur.close()
        conn.close()
        return redirect(url_for("painel_aluno.painel"))

    try:
        cur.execute("SELECT faixa, graduacao FROM graduacao WHERE id = %s", (aluno.get("graduacao_id"),))
        g = cur.fetchone()
        if g:
            aluno["faixa_nome"] = g.get("faixa")
            aluno["graduacao_nome"] = g.get("graduacao")
        # Uma faixa por modalidade no currículo impresso, como na tela.
        from utils import graduacao_modalidade as grad_mod
        aluno["faixas_modalidade"] = grad_mod.faixas_por_modalidade(cur, [aluno["id"]]).get(aluno["id"], [])
    except Exception:
        pass
    aluno.setdefault("faixa_nome", None)
    aluno.setdefault("graduacao_nome", None)
    aluno["email_curriculo"] = aluno.get("email") or getattr(current_user, "email", None)
    aluno["telefone_curriculo"] = aluno.get("telefone_celular") or aluno.get("telefone") or ""
    exame = aluno.get("ultimo_exame_faixa")
    if exame and hasattr(exame, "strftime"):
        aluno["ultimo_exame_faixa_formatada"] = exame.strftime("%d/%m/%Y")
    else:
        try:
            aluno["ultimo_exame_faixa_formatada"] = datetime.strptime(str(exame)[:10], "%Y-%m-%d").strftime("%d/%m/%Y") if exame else None
        except (ValueError, TypeError):
            aluno["ultimo_exame_faixa_formatada"] = str(exame) if exame else None
    _build_endereco_completo(aluno)

    tipo = (aluno.get("tipo_aluno") or "").strip().lower()
    aluno["classe_categoria"] = {"infantil": "Infantil", "juvenil": "Juvenil", "adulto": "Adulto"}.get(tipo, "")
    aluno["proxima_faixa"] = "—"
    try:
        cur.execute("SELECT id, faixa, graduacao FROM graduacao ORDER BY id")
        faixas = cur.fetchall()
        gid = aluno.get("graduacao_id")
        for i, f in enumerate(faixas):
            if f["id"] == gid and i + 1 < len(faixas):
                proxima = faixas[i + 1]
                aluno["proxima_faixa"] = f"{proxima.get('faixa', '')} {proxima.get('graduacao', '')}".strip() or "—"
                break
    except Exception:
        pass

    aluno["modalidades"] = []
    try:
        cur.execute("SELECT m.id, m.nome FROM modalidade m INNER JOIN aluno_modalidades am ON am.modalidade_id = m.id WHERE am.aluno_id = %s", (aluno["id"],))
        aluno["modalidades"] = cur.fetchall()
    except Exception:
        pass

    cur.close()
    conn.close()

    return render_template(
        "painel_aluno/curriculo_impressao.html",
        aluno=aluno,
    )
