"""Visitantes, aulas experimentais e diárias. Mesmo blueprint da academia."""
from datetime import date, timedelta
from flask import render_template, redirect, url_for, flash, session, request, jsonify, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from utils.financeiro_core import espelhar_receita

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _get_academia_gerenciamento, academia_bp,
)


def _calcular_idade_visitante(data_nascimento):
    """Calcula idade a partir da data de nascimento."""
    if not data_nascimento:
        return None
    try:
        from datetime import datetime
        if isinstance(data_nascimento, str):
            nasc = datetime.strptime(data_nascimento[:10], "%Y-%m-%d").date()
        else:
            nasc = data_nascimento
        hoje = date.today()
        idade = hoje.year - nasc.year - ((hoje.month, hoje.day) < (nasc.month, nasc.day))
        return idade
    except Exception:
        return None


def _contar_abas_visitantes(cur, academia_id):
    """Quantidade que espera decisão em cada aba de visitantes.

    Ficava embutido na lista; as outras três telas não tinham as contagens e por
    isso nem podiam mostrar a barra de abas. Tolerante a falha por consulta: uma
    tabela que ainda não existe zera aquela aba em vez de derrubar a tela.
    """
    abas = {"solicitacoes": 0, "diarias": 0, "matriculas": 0}
    consultas = (
        ("solicitacoes", """SELECT COUNT(*) c FROM aulas_experimentais ae
                            JOIN visitantes v ON v.id = ae.visitante_id
                            WHERE v.id_academia = %s AND ae.status = 'pendente'"""),
        ("diarias", """SELECT COUNT(*) c FROM pagamentos_diaria p
                       JOIN visitantes v ON v.id = p.visitante_id
                       WHERE v.id_academia = %s AND p.status = 'pendente'"""),
        ("matriculas", """SELECT COUNT(*) c FROM solicitacoes_mensalidade s
                          JOIN visitantes v ON v.id = s.visitante_id
                          WHERE v.id_academia = %s AND s.status = 'pendente'"""),
    )
    for chave, sql in consultas:
        try:
            cur.execute(sql, (academia_id,))
            linha = cur.fetchone() or {}
            abas[chave] = (linha.get("c") if isinstance(linha, dict) else linha[0]) or 0
        except Exception:
            pass
    return abas


@academia_bp.route("/visitantes")
@login_required
def lista_visitantes():
    """Lista todos os visitantes da academia com histórico."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin") or
        current_user.has_role("gestor_federacao") or
        current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    
    session["modo_painel"] = "academia"
    session["academia_gerenciamento_id"] = academia_id
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Buscar todos os visitantes da academia
        cur.execute("""
            SELECT v.*, u.email AS usuario_email,
                   COUNT(DISTINCT ae.id) AS total_aulas,
                   COUNT(DISTINCT CASE WHEN ae.presente = 1 THEN ae.id END) AS aulas_presentes,
                   MAX(ae.data_aula) AS ultima_aula
            FROM visitantes v
            LEFT JOIN usuarios u ON u.id = v.usuario_id
            LEFT JOIN aulas_experimentais ae ON ae.visitante_id = v.id
            WHERE v.id_academia = %s
            GROUP BY v.id
            ORDER BY v.criado_em DESC
        """, (academia_id,))
        visitantes = cur.fetchall()
        
        # Processar dados
        for v in visitantes:
            v["idade"] = _calcular_idade_visitante(v.get("data_nascimento"))
            if v.get("foto"):
                v["foto_url"] = f"uploads/{v['foto']}"
            else:
                v["foto_url"] = None
        
        # Estatísticas
        cur.execute("""
            SELECT
                COUNT(*) AS total_visitantes,
                COUNT(CASE WHEN ativo = 1 THEN 1 END) AS visitantes_ativos,
                COUNT(DISTINCT ae.visitante_id) AS visitantes_com_aulas
            FROM visitantes v
            LEFT JOIN aulas_experimentais ae ON ae.visitante_id = v.id
            WHERE v.id_academia = %s
        """, (academia_id,))
        stats = cur.fetchone()

        # Quantos viraram aluno — é o desfecho que a tela quer medir.
        # O vínculo é pelo CPF (o cadastro de visitante não guarda aluno_id).
        try:
            cur.execute("""
                SELECT COUNT(*) AS c
                FROM visitantes v
                WHERE v.id_academia = %s AND v.cpf IS NOT NULL AND v.cpf <> ''
                  AND EXISTS (
                      SELECT 1 FROM alunos a
                      WHERE a.id_academia = v.id_academia
                        AND REGEXP_REPLACE(a.cpf, '[^0-9]', '') = REGEXP_REPLACE(v.cpf, '[^0-9]', '')
                  )
            """, (academia_id,))
            stats["convertidos"] = cur.fetchone().get("c", 0) or 0
        except Exception:
            stats["convertidos"] = 0

    except Exception as e:
        flash(f"Erro ao carregar visitantes: {e}", "danger")
        visitantes = []
        stats = {"total_visitantes": 0, "visitantes_ativos": 0,
                 "visitantes_com_aulas": 0, "convertidos": 0}

    # Contadores das abas (as outras três telas de visitantes).
    abas = _contar_abas_visitantes(cur, academia_id)

    try:
        cur.close()
        conn.close()
    except Exception:
        pass

    # Filtros da tela (aplicados em memória: a lista de visitantes é curta).
    busca = (request.args.get("busca") or "").strip()
    status_f = (request.args.get("status") or "").strip().lower()
    ultima_f = (request.args.get("ultima_aula") or "").strip().lower()
    total_sem_filtro = len(visitantes)
    if busca:
        alvo = busca.lower()
        so_digitos = "".join(filter(str.isdigit, busca))
        visitantes = [
            v for v in visitantes
            if alvo in (v.get("nome") or "").lower()
            or (so_digitos and so_digitos in "".join(filter(str.isdigit, str(v.get("telefone") or ""))))
        ]
    if status_f == "ativo":
        visitantes = [v for v in visitantes if v.get("ativo")]
    elif status_f == "inativo":
        visitantes = [v for v in visitantes if not v.get("ativo")]
    if ultima_f in ("30", "90"):
        limite = date.today() - timedelta(days=int(ultima_f))
        def _dt(v):
            d = v.get("ultima_aula")
            return d.date() if hasattr(d, "date") else d
        visitantes = [v for v in visitantes if _dt(v) and _dt(v) >= limite]
    elif ultima_f == "sem":
        visitantes = [v for v in visitantes if not v.get("ultima_aula")]

    return render_template(
        "academia/visitantes/lista.html",
        visitantes=visitantes,
        stats=stats,
        abas=abas,
        academias=academias,
        academia_id=academia_id,
        academia=next((a for a in academias if a.get("id") == academia_id), None),
        busca=busca,
        status_f=status_f,
        ultima_f=ultima_f,
        total_sem_filtro=total_sem_filtro,
        filtrado=bool(busca or status_f or ultima_f),
    )


# ======================================================
# 🔹 Novo Visitante (cadastro manual pela academia)
# ======================================================
@academia_bp.route("/visitantes/novo", methods=["GET", "POST"])
@login_required
def novo_visitante():
    """Cadastro manual de visitante pela academia, com opção de já agendar a aula experimental."""
    from datetime import datetime
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin") or
        current_user.has_role("gestor_federacao") or
        current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))

    session["modo_painel"] = "academia"
    session["academia_gerenciamento_id"] = academia_id

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)

    cur.execute(
        "SELECT TurmaID AS turma_id, Nome AS turma_nome, DiasHorario FROM turmas WHERE id_academia = %s ORDER BY Nome",
        (academia_id,),
    )
    turmas = cur.fetchall()

    if request.method == "POST":
        nome = (request.form.get("nome") or "").strip()
        email = (request.form.get("email") or "").strip() or None
        telefone = (request.form.get("telefone") or "").strip() or None
        data_nascimento = (request.form.get("data_nascimento") or "").strip() or None
        turma_id = request.form.get("turma_id", type=int)
        data_aula = (request.form.get("data_aula") or "").strip()

        if not nome:
            flash("Informe o nome do visitante.", "danger")
            cur.close()
            conn.close()
            return redirect(url_for("academia.novo_visitante", academia_id=academia_id))

        # Se informou turma, precisa de data (e vice-versa)
        agendar = bool(turma_id or data_aula)
        data_aula_obj = None
        if agendar:
            if not turma_id or not data_aula:
                flash("Para agendar a aula experimental, informe turma e data.", "danger")
                cur.close()
                conn.close()
                return redirect(url_for("academia.novo_visitante", academia_id=academia_id))
            try:
                data_aula_obj = datetime.strptime(data_aula, "%Y-%m-%d").date()
            except Exception:
                flash("Data da aula inválida.", "danger")
                cur.close()
                conn.close()
                return redirect(url_for("academia.novo_visitante", academia_id=academia_id))
            if not any(t["turma_id"] == turma_id for t in turmas):
                flash("Turma inválida.", "danger")
                cur.close()
                conn.close()
                return redirect(url_for("academia.novo_visitante", academia_id=academia_id))

        try:
            cur.execute(
                "SELECT aulas_experimentais_permitidas FROM academias WHERE id = %s",
                (academia_id,),
            )
            acad_cfg = cur.fetchone() or {}
            limite_aulas = acad_cfg.get("aulas_experimentais_permitidas")

            cur.execute(
                """
                INSERT INTO visitantes (nome, email, telefone, data_nascimento, usuario_id,
                                        id_academia, aulas_experimentais_permitidas, ativo)
                VALUES (%s, %s, %s, %s, NULL, %s, %s, 1)
                """,
                (nome, email, telefone, data_nascimento or None, academia_id, limite_aulas),
            )
            visitante_id = cur.lastrowid

            if agendar:
                # Cadastrada pela academia já entra aprovada
                cur.execute(
                    """
                    INSERT INTO aulas_experimentais (visitante_id, turma_id, data_aula, presente, aprovado, observacoes, registrado_por)
                    VALUES (%s, %s, %s, 0, 1, %s, %s)
                    """,
                    (visitante_id, turma_id, data_aula, "Cadastrado manualmente pela academia", current_user.id),
                )
                cur.execute(
                    "INSERT IGNORE INTO visitante_turmas (visitante_id, turma_id, data_inscricao) VALUES (%s, %s, %s)",
                    (visitante_id, turma_id, date.today()),
                )
            conn.commit()
        except Exception as e:
            conn.rollback()
            cur.close()
            conn.close()
            flash(f"Erro ao cadastrar visitante: {e}", "danger")
            return redirect(url_for("academia.novo_visitante", academia_id=academia_id))

        cur.close()
        conn.close()
        flash(
            f"Visitante '{nome}' cadastrado com sucesso." + (" Aula experimental agendada." if agendar else ""),
            "success",
        )
        return redirect(url_for("academia.detalhes_visitante", visitante_id=visitante_id, academia_id=academia_id))

    cur.close()
    conn.close()
    return render_template(
        "academia/visitantes/novo.html",
        turmas=turmas,
        academias=academias,
        academia_id=academia_id,
    )


# ======================================================
# 🔹 Detalhes do Visitante
# ======================================================
@academia_bp.route("/visitantes/<int:visitante_id>")
@login_required
def detalhes_visitante(visitante_id):
    """Detalhes e histórico completo de um visitante."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin") or
        current_user.has_role("gestor_federacao") or
        current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Buscar visitante
        cur.execute("""
            SELECT v.*, u.email AS usuario_email, ac.nome AS academia_nome
            FROM visitantes v
            LEFT JOIN usuarios u ON u.id = v.usuario_id
            LEFT JOIN academias ac ON ac.id = v.id_academia
            WHERE v.id = %s AND v.id_academia = %s
        """, (visitante_id, academia_id))
        visitante = cur.fetchone()
        
        if not visitante:
            flash("Visitante não encontrado.", "danger")
            conn.close()
            return redirect(url_for("academia.lista_visitantes", academia_id=academia_id))
        
        visitante["idade"] = _calcular_idade_visitante(visitante.get("data_nascimento"))
        
        # Buscar histórico completo de aulas
        cur.execute("""
            SELECT ae.*, t.Nome AS turma_nome, t.DiasHorario,
                   u.nome AS registrado_por_nome
            FROM aulas_experimentais ae
            INNER JOIN turmas t ON t.TurmaID = ae.turma_id
            LEFT JOIN usuarios u ON u.id = ae.registrado_por
            WHERE ae.visitante_id = %s
            ORDER BY ae.data_aula DESC
        """, (visitante_id,))
        historico_aulas = cur.fetchall()
        
    except Exception as e:
        flash(f"Erro ao carregar dados: {e}", "danger")
        visitante = None
        historico_aulas = []
    finally:
        cur.close()
        conn.close()
    
    return render_template(
        "academia/visitantes/detalhes.html",
        visitante=visitante,
        historico_aulas=historico_aulas,
        academias=academias,
        academia_id=academia_id,
    )


# ======================================================
# 🔹 Solicitações de Aulas Experimentais (Aprovação)
# ======================================================
@academia_bp.route("/visitantes/solicitacoes")
@login_required
def solicitacoes_aulas():
    """Lista solicitações de aulas experimentais pendentes de aprovação."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin") or
        current_user.has_role("gestor_federacao") or
        current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    
    session["modo_painel"] = "academia"
    session["academia_gerenciamento_id"] = academia_id
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Buscar aulas experimentais agendadas (pendentes e futuras)
        cur.execute("""
            SELECT ae.*, v.nome AS visitante_nome, v.foto AS visitante_foto,
                   v.email AS visitante_email, v.telefone AS visitante_telefone,
                   v.data_nascimento AS visitante_data_nascimento,
                   t.Nome AS turma_nome, t.DiasHorario,
                   CASE 
                       WHEN ae.data_aula < CURDATE() THEN 'realizada'
                       WHEN ae.data_aula = CURDATE() THEN 'hoje'
                       ELSE 'agendada'
                   END AS status_aula
            FROM aulas_experimentais ae
            INNER JOIN visitantes v ON v.id = ae.visitante_id
            INNER JOIN turmas t ON t.TurmaID = ae.turma_id
            WHERE v.id_academia = %s
            ORDER BY ae.data_aula ASC, ae.registrado_em DESC
        """, (academia_id,))
        solicitacoes = cur.fetchall()
        
        # Separar por status e aprovação
        # Pendentes: agendadas e não aprovadas
        pendentes = [s for s in solicitacoes if s["status_aula"] == "agendada" and not s.get("aprovado")]
        # Hoje: aulas de hoje (aprovadas ou não)
        hoje = [s for s in solicitacoes if s["status_aula"] == "hoje"]
        # Realizadas: aulas passadas
        realizadas = [s for s in solicitacoes if s["status_aula"] == "realizada"]
        
        # Processar dados
        for s in solicitacoes:
            s["idade"] = _calcular_idade_visitante(s.get("visitante_data_nascimento"))
            if s.get("visitante_foto"):
                s["foto_url"] = f"uploads/{s['visitante_foto']}"
            else:
                s["foto_url"] = None
        
    except Exception as e:
        flash(f"Erro ao carregar solicitações de aulas: {e}", "danger")
        pendentes = []
        hoje = []
        realizadas = []
    finally:
        # As abas precisam das contagens ANTES do fechamento: `_consulta` engole
        # exceção e devolveria zero em todas, sem erro nenhum.
        abas = _contar_abas_visitantes(cur, academia_id)
        cur.close()
        conn.close()
    
    return render_template(
        "academia/visitantes/solicitacoes.html",
        abas=abas,
        pendentes=pendentes,
        hoje=hoje,
        realizadas=realizadas,
        academias=academias,
        academia_id=academia_id,
    )


# ======================================================
# 🔹 Aprovar/Rejeitar Solicitação
# ======================================================
@academia_bp.route("/visitantes/solicitacoes/<int:aula_id>/aprovar", methods=["POST"])
@login_required
def aprovar_solicitacao(aula_id):
    """Aprova uma solicitação de aula experimental."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin")
    ):
        return jsonify({"ok": False, "msg": "Acesso negado"}), 403
    
    academia_id, _ = _get_academia_gerenciamento()
    if not academia_id:
        return jsonify({"ok": False, "msg": "Academia não encontrada"}), 400
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Verificar se a aula pertence à academia
        cur.execute("""
            SELECT ae.*, v.id_academia
            FROM aulas_experimentais ae
            INNER JOIN visitantes v ON v.id = ae.visitante_id
            WHERE ae.id = %s AND v.id_academia = %s
        """, (aula_id, academia_id))
        aula = cur.fetchone()
        
        if not aula:
            conn.close()
            return jsonify({"ok": False, "msg": "Solicitação não encontrada"}), 404
        
        # Marcar como aprovado
        cur.execute("""
            UPDATE aulas_experimentais 
            SET aprovado = 1 
            WHERE id = %s
        """, (aula_id,))
        
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "msg": "Solicitação aprovada com sucesso! O visitante aparecerá na chamada."})
        
    except Exception as e:
        conn.close()
        current_app.logger.error("Erro interno: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Erro interno no servidor. Tente novamente."}), 500


# ======================================================
# 🔹 Cancelar/Rejeitar Solicitação
# ======================================================
@academia_bp.route("/visitantes/solicitacoes/<int:aula_id>/cancelar", methods=["POST"])
@login_required
def cancelar_solicitacao(aula_id):
    """Cancela/rejeita uma solicitação de aula experimental."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin")
    ):
        return jsonify({"ok": False, "msg": "Acesso negado"}), 403
    
    academia_id, _ = _get_academia_gerenciamento()
    if not academia_id:
        return jsonify({"ok": False, "msg": "Academia não encontrada"}), 400
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Verificar se a aula pertence à academia
        cur.execute("""
            SELECT ae.*, v.id_academia
            FROM aulas_experimentais ae
            INNER JOIN visitantes v ON v.id = ae.visitante_id
            WHERE ae.id = %s AND v.id_academia = %s
        """, (aula_id, academia_id))
        aula = cur.fetchone()
        
        if not aula:
            conn.close()
            return jsonify({"ok": False, "msg": "Solicitação não encontrada"}), 404
        
        # Só pode cancelar se ainda não foi realizada
        if aula["data_aula"] < date.today():
            conn.close()
            return jsonify({"ok": False, "msg": "Não é possível cancelar uma aula já realizada"}), 400
        
        # Deletar aula experimental
        cur.execute("DELETE FROM aulas_experimentais WHERE id = %s", (aula_id,))
        
        # Atualizar contador de aulas realizadas
        cur.execute("""
            UPDATE visitantes
            SET aulas_experimentais_realizadas = (
                SELECT COUNT(*) FROM aulas_experimentais
                WHERE visitante_id = %s AND presente = 1 AND data_aula <= CURDATE()
            )
            WHERE id = %s
        """, (aula["visitante_id"], aula["visitante_id"]))
        
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "msg": "Solicitação cancelada com sucesso"})
        
    except Exception as e:
        conn.rollback()
        conn.close()
        current_app.logger.error("Erro interno: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Erro interno no servidor. Tente novamente."}), 500


# ======================================================
# 🔹 Pagamentos de Diária - Listar e Aprovar
# ======================================================
@academia_bp.route("/visitantes/pagamentos-diaria")
@login_required
def pagamentos_diaria():
    """Lista pagamentos de diária pendentes de confirmação."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        cur.execute("""
            SELECT vpd.*, v.nome AS visitante_nome, v.email AS visitante_email,
                   ae.data_aula, t.Nome AS turma_nome
            FROM visitante_pagamentos_diaria vpd
            INNER JOIN visitantes v ON v.id = vpd.visitante_id
            INNER JOIN aulas_experimentais ae ON ae.id = vpd.aula_experimental_id
            INNER JOIN turmas t ON t.TurmaID = ae.turma_id
            WHERE v.id_academia = %s
            ORDER BY vpd.criado_em DESC
        """, (academia_id,))
        pagamentos = cur.fetchall()
    except Exception as e:
        flash(f"Erro ao carregar pagamentos: {e}", "danger")
        pagamentos = []
    finally:
        # As abas precisam das contagens ANTES do fechamento: `_consulta` engole
        # exceção e devolveria zero em todas, sem erro nenhum.
        abas = _contar_abas_visitantes(cur, academia_id)
        cur.close()
        conn.close()
    
    return render_template("academia/visitantes/pagamentos_diaria.html",
                         abas=abas,
                         pagamentos=pagamentos, academias=academias, academia_id=academia_id)


@academia_bp.route("/visitantes/pagamentos-diaria/<int:pagamento_id>/confirmar", methods=["POST"])
@login_required
def confirmar_pagamento_diaria(pagamento_id):
    """Confirma pagamento de diária e gera receita."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin")
    ):
        return jsonify({"ok": False, "msg": "Acesso negado"}), 403
    
    academia_id, _ = _get_academia_gerenciamento()
    if not academia_id:
        return jsonify({"ok": False, "msg": "Academia não encontrada"}), 400
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Buscar pagamento
        cur.execute("""
            SELECT vpd.*, v.id_academia, v.nome AS visitante_nome
            FROM visitante_pagamentos_diaria vpd
            INNER JOIN visitantes v ON v.id = vpd.visitante_id
            WHERE vpd.id = %s AND v.id_academia = %s
        """, (pagamento_id, academia_id))
        pagamento = cur.fetchone()
        
        if not pagamento:
            conn.close()
            return jsonify({"ok": False, "msg": "Pagamento não encontrado"}), 404
        
        if pagamento["status"] != "pago":
            conn.close()
            return jsonify({"ok": False, "msg": "Pagamento não está aguardando confirmação"}), 400
        
        # Criar receita
        hoje = date.today().strftime("%Y-%m-%d")
        descricao = f"Diária de visitante - {pagamento['visitante_nome']}"
        valor = float(pagamento["valor"])
        
        cur.execute("""
            INSERT INTO receitas (descricao, valor, data, categoria, id_academia, criado_por)
            VALUES (%s, %s, %s, 'Diária de Visitante', %s, %s)
        """, (descricao, valor, hoje, academia_id, current_user.id))
        espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
        receita_id = cur.lastrowid
        
        # Atualizar pagamento e aprovar aula
        cur.execute("""
            UPDATE visitante_pagamentos_diaria 
            SET status = 'confirmado', pagamento_confirmado_em = NOW(), 
                confirmado_por = %s, receita_id = %s
            WHERE id = %s
        """, (current_user.id, receita_id, pagamento_id))
        
        # Aprovar aula experimental
        cur.execute("""
            UPDATE aulas_experimentais 
            SET aprovado = 1 
            WHERE id = %s
        """, (pagamento["aula_experimental_id"],))
        
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "msg": "Pagamento confirmado e receita gerada com sucesso!"})
        
    except Exception as e:
        conn.rollback()
        conn.close()
        current_app.logger.error("Erro interno: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Erro interno no servidor. Tente novamente."}), 500


# ======================================================
# 🔹 Matrículas Realizadas - Listar e Aprovar
# ======================================================
@academia_bp.route("/visitantes/solicitacoes-mensalidade")
@login_required
def solicitacoes_mensalidade():
    """Lista matrículas realizadas pendentes de aprovação."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("admin")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        cur.execute("""
            SELECT vsm.*, v.nome AS visitante_nome, v.email AS visitante_email,
                   v.usuario_id, v.id_academia, m.nome AS mensalidade_nome, m.valor AS mensalidade_valor
            FROM visitante_solicitacoes_mensalidade vsm
            INNER JOIN visitantes v ON v.id = vsm.visitante_id
            INNER JOIN mensalidades m ON m.id = vsm.mensalidade_id
            WHERE v.id_academia = %s AND vsm.status = 'pendente'
            ORDER BY vsm.solicitado_em DESC
        """, (academia_id,))
        solicitacoes = cur.fetchall()
    except Exception as e:
        flash(f"Erro ao carregar matrículas: {e}", "danger")
        solicitacoes = []
    finally:
        # As abas precisam das contagens ANTES do fechamento: `_consulta` engole
        # exceção e devolveria zero em todas, sem erro nenhum.
        abas = _contar_abas_visitantes(cur, academia_id)
        cur.close()
        conn.close()
    
    return render_template("academia/visitantes/solicitacoes_mensalidade.html",
                         abas=abas,
                         solicitacoes=solicitacoes, academias=academias, academia_id=academia_id)


@academia_bp.route("/visitantes/solicitacoes-mensalidade/<int:solicitacao_id>/aprovar", methods=["POST"])
@login_required
def aprovar_solicitacao_mensalidade(solicitacao_id):
    """Aprova matrícula e promove visitante a aluno."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("admin")
    ):
        return jsonify({"ok": False, "msg": "Acesso negado"}), 403
    
    academia_id, _ = _get_academia_gerenciamento()
    if not academia_id:
        return jsonify({"ok": False, "msg": "Academia não encontrada"}), 400
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Buscar solicitação
        cur.execute("""
            SELECT vsm.*, v.*, m.valor AS mensalidade_valor, m.nome AS mensalidade_nome
            FROM visitante_solicitacoes_mensalidade vsm
            INNER JOIN visitantes v ON v.id = vsm.visitante_id
            INNER JOIN mensalidades m ON m.id = vsm.mensalidade_id
            WHERE vsm.id = %s AND v.id_academia = %s AND vsm.status = 'pendente'
        """, (solicitacao_id, academia_id))
        solicitacao = cur.fetchone()
        
        if not solicitacao:
            conn.close()
            return jsonify({"ok": False, "msg": "Solicitação não encontrada"}), 404
        
        # Criar registro de aluno
        from datetime import datetime
        hoje = date.today()
        ano_atual = hoje.year
        
        cur.execute("""
            INSERT INTO alunos (nome, email, telefone, data_nascimento, foto, usuario_id, id_academia, ativo)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 1)
        """, (
            solicitacao["nome"],
            solicitacao.get("email"),
            solicitacao.get("telefone"),
            solicitacao.get("data_nascimento"),
            solicitacao.get("foto"),
            solicitacao["usuario_id"],
            academia_id
        ))
        aluno_id = cur.lastrowid
        
        # Vincular mensalidade ao aluno
        cur.execute("""
            INSERT INTO mensalidade_aluno (mensalidade_id, aluno_id, valor, status)
            VALUES (%s, %s, %s, 'pendente')
        """, (solicitacao["mensalidade_id"], aluno_id, solicitacao["mensalidade_valor"]))
        
        # Gerar mensalidades até o final do ano
        mes_atual = hoje.month
        for mes in range(mes_atual, 13):  # De mes_atual até dezembro
            data_vencimento = date(ano_atual, mes, 1)
            cur.execute("""
                INSERT INTO mensalidade_aluno (mensalidade_id, aluno_id, valor, status, data_vencimento)
                VALUES (%s, %s, %s, 'pendente', %s)
            """, (solicitacao["mensalidade_id"], aluno_id, solicitacao["mensalidade_valor"], data_vencimento))
        
        # Adicionar role "aluno" ao usuário
        cur.execute("SELECT id FROM roles WHERE chave = 'aluno' LIMIT 1")
        role_aluno = cur.fetchone()
        if role_aluno:
            # Aluno DESTA academia (MM-14), não de todas as do usuário.
            from utils.acesso_academia import inserir_papel
            inserir_papel(cur, solicitacao["usuario_id"], role_aluno["id"], academia_id)
        
        # Atualizar solicitação
        cur.execute("""
            UPDATE visitante_solicitacoes_mensalidade 
            SET status = 'aprovado', aprovado_em = NOW(), aprovado_por = %s
            WHERE id = %s
        """, (current_user.id, solicitacao_id))
        
        # Desativar visitante (agora é aluno)
        cur.execute("UPDATE visitantes SET ativo = 0 WHERE id = %s", (solicitacao["visitante_id"],))
        
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "msg": "Visitante promovido a aluno com sucesso! Mensalidades geradas até o final do ano."})
        
    except Exception as e:
        conn.rollback()
        conn.close()
        current_app.logger.error("Erro interno: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Erro interno no servidor. Tente novamente."}), 500
