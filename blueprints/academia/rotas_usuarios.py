"""Usuários da academia: lista, cadastro e alunos para vínculo.
Mesmo blueprint da academia."""
from flask import render_template, redirect, url_for, flash, session, request, jsonify, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from werkzeug.security import generate_password_hash
from math import ceil
from utils.academias_usuario import academias_ids as _get_academias_ids

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _get_academia_gerenciamento, academia_bp,
)


# =====================================================
# 🔹 Lista de Usuários da Academia
# =====================================================
def _papel_acad_lista(alias, academia_id=None):
    """Filtro "papel valendo na academia" para a lista de usuários: a academia
    informada ou, sem ela, a da linha (`ua.academia_id`)."""
    from utils.acesso_academia import sql_papel_na_academia
    return sql_papel_na_academia(alias, str(int(academia_id)) if academia_id else "ua.academia_id")


@academia_bp.route("/usuarios")
@login_required
def lista_usuarios():
    """Lista usuários vinculados à academia ou à associação."""
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin") or
        current_user.has_role("gestor_federacao") or
        current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    # Verificar se está no modo associação
    origem_associacao = request.args.get("origem") == "associacao"
    modo_associacao = (
        origem_associacao or 
        (session.get("modo_painel") == "associacao" and current_user.has_role("gestor_associacao"))
    )
    
    busca = request.args.get("busca", "").strip()
    status_filtro = (request.args.get("status") or "ativos").lower()
    if status_filtro not in ("ativos", "inativos", "todos"):
        status_filtro = "ativos"
    # Quando há busca na URL mas não há parâmetro 'page', resetar para página 1
    # Isso garante que a busca seja aplicada em toda a base antes da paginação
    tem_busca = bool(busca)
    tem_page_param = "page" in request.args

    if tem_busca and not tem_page_param:
        # Nova busca: resetar para página 1
        page = 1
    else:
        page = int(request.args.get("page", 1))

    por_pagina = 12
    offset = (page - 1) * por_pagina

    # SQL parcial de status: aplicado em todas as queries
    if status_filtro == "ativos":
        sql_status = "AND COALESCE(u.ativo, 1) = 1"
    elif status_filtro == "inativos":
        sql_status = "AND COALESCE(u.ativo, 1) = 0"
    else:
        sql_status = ""

    # Recorte por papel. Entra como id inteiro, validado adiante contra os papéis
    # existentes, para poder ser embutido no SQL sem mexer nas tuplas de
    # parâmetros das consultas (que são posicionais e montadas em vários ramos).
    papel_id = request.args.get("papel", type=int)
    sql_papel = ""
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True, buffered=True)

    # Papéis disponíveis para o filtro (e validação do id recebido).
    try:
        cur.execute(
            "SELECT id, nome, COALESCE(chave, LOWER(REPLACE(nome,' ','_'))) AS chave FROM roles ORDER BY nome"
        )
        papeis_opts = cur.fetchall()
    except Exception:
        papeis_opts = []
    if papel_id and papel_id in {p["id"] for p in papeis_opts}:
        sql_papel = (
            " AND EXISTS (SELECT 1 FROM roles_usuario ru2"
            f" WHERE ru2.usuario_id = u.id AND ru2.role_id = {int(papel_id)}"
            # Papel valendo na academia da linha (MM-14).
            + _papel_acad_lista("ru2")
            + ")"
        )
    else:
        papel_id = None

    try:
        if modo_associacao and current_user.has_role("gestor_associacao"):
            # Modo associação: buscar usuários de todas as academias da associação
            associacao_id = getattr(current_user, "id_associacao", None)
            if not associacao_id:
                flash("Associação não encontrada.", "warning")
                cur.close()
                conn.close()
                return redirect(url_for("painel.home"))
            
            # Buscar academias da associação
            cur.execute("SELECT id, nome FROM academias WHERE id_associacao = %s ORDER BY nome", (associacao_id,))
            academias = cur.fetchall()
            
            if not academias:
                flash("Nenhuma academia encontrada nesta associação.", "warning")
                cur.close()
                conn.close()
                return redirect(url_for("associacao.gerenciamento_associacao"))
            
            academia_ids = [ac["id"] for ac in academias]
            academia_id_selecionada = request.args.get("academia_id", type=int)
            
            # Se uma academia específica foi selecionada, filtrar por ela; senão, mostrar todas
            if academia_id_selecionada and academia_id_selecionada in academia_ids:
                filtro_academia = "ua.academia_id = %s"
                params_base = [academia_id_selecionada]
                academia_nome = next((ac["nome"] for ac in academias if ac["id"] == academia_id_selecionada), "Academia")
                academia_id = academia_id_selecionada
            else:
                # Mostrar usuários de todas as academias da associação
                placeholders = ",".join(["%s"] * len(academia_ids))
                filtro_academia = f"ua.academia_id IN ({placeholders})"
                params_base = academia_ids
                academia_nome = "Associação"
                academia_id = None
            
            # Contar total de usuários
            if busca:
                params_count = tuple(params_base) + (f"%{busca}%", f"%{busca}%")
                cur.execute(f"""
                    SELECT COUNT(DISTINCT u.id) AS total
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    WHERE {filtro_academia}
                    {sql_status}{sql_papel}
                    AND (u.nome LIKE %s OR u.email LIKE %s)
                """, params_count)
            else:
                cur.execute(f"""
                    SELECT COUNT(DISTINCT u.id) AS total
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    WHERE {filtro_academia}
                    {sql_status}{sql_papel}
                """, tuple(params_base))
            
            result_total = cur.fetchone()
            total = result_total["total"] if result_total else 0
            total_paginas = ceil(total / por_pagina) if total > 0 else 1
            
            # Buscar usuários com informações das academias vinculadas
            if busca:
                params_query = tuple(params_base) + (f"%{busca}%", f"%{busca}%", por_pagina, offset)
                cur.execute(f"""
                    SELECT DISTINCT u.id, u.nome, u.email, u.cpf, u.foto, u.criado_em,
                           COALESCE(u.ativo, 1) AS ativo,
                           GROUP_CONCAT(DISTINCT ac.nome ORDER BY ac.nome SEPARATOR ', ') AS academias_vinculadas
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    INNER JOIN academias ac ON ac.id = ua.academia_id
                    WHERE {filtro_academia}
                    {sql_status}{sql_papel}
                    AND (u.nome LIKE %s OR u.email LIKE %s)
                    GROUP BY u.id, u.nome, u.email, u.cpf, u.foto, u.criado_em, u.ativo
                    ORDER BY u.nome
                    LIMIT %s OFFSET %s
                """, params_query)
            else:
                params_query = tuple(params_base) + (por_pagina, offset)
                cur.execute(f"""
                    SELECT DISTINCT u.id, u.nome, u.email, u.cpf, u.foto, u.criado_em,
                           COALESCE(u.ativo, 1) AS ativo,
                           GROUP_CONCAT(DISTINCT ac.nome ORDER BY ac.nome SEPARATOR ', ') AS academias_vinculadas
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    INNER JOIN academias ac ON ac.id = ua.academia_id
                    WHERE {filtro_academia}
                    {sql_status}{sql_papel}
                    GROUP BY u.id, u.nome, u.email, u.cpf, u.foto, u.criado_em, u.ativo
                    ORDER BY u.nome
                    LIMIT %s OFFSET %s
                """, params_query)

            usuarios = cur.fetchall()
            
            # Buscar nome da associação
            cur.execute("SELECT nome FROM associacoes WHERE id = %s", (associacao_id,))
            result_assoc = cur.fetchone()
            associacao_nome = result_assoc["nome"] if result_assoc else None
            
        else:
            # Modo academia: comportamento original
            academia_id, academias = _get_academia_gerenciamento()
            if not academia_id:
                flash("Nenhuma academia disponível.", "warning")
                cur.close()
                conn.close()
                return redirect(url_for("painel.home"))
            
            session["modo_painel"] = "academia"
            session["academia_gerenciamento_id"] = academia_id
            
            # Buscar nome da academia
            cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
            result_academia = cur.fetchone()
            academia_nome = result_academia["nome"] if result_academia else "Academia"
            associacao_nome = None
            
            # Contar total de usuários vinculados à academia
            if busca:
                cur.execute(f"""
                    SELECT COUNT(DISTINCT u.id) AS total
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    WHERE ua.academia_id = %s
                    {sql_status}{sql_papel}
                    AND (u.nome LIKE %s OR u.email LIKE %s)
                """, (academia_id, f"%{busca}%", f"%{busca}%"))
            else:
                cur.execute(f"""
                    SELECT COUNT(DISTINCT u.id) AS total
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    WHERE ua.academia_id = %s
                    {sql_status}{sql_papel}
                """, (academia_id,))
            
            result_total = cur.fetchone()
            total = result_total["total"] if result_total else 0
            total_paginas = ceil(total / por_pagina) if total > 0 else 1
            
            # Buscar usuários vinculados à academia
            if busca:
                cur.execute(f"""
                    SELECT DISTINCT u.id, u.nome, u.email, u.cpf, u.foto, u.criado_em,
                           COALESCE(u.ativo, 1) AS ativo,
                           NULL AS academias_vinculadas
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    WHERE ua.academia_id = %s
                    {sql_status}{sql_papel}
                    AND (u.nome LIKE %s OR u.email LIKE %s)
                    ORDER BY u.nome
                    LIMIT %s OFFSET %s
                """, (academia_id, f"%{busca}%", f"%{busca}%", por_pagina, offset))
            else:
                cur.execute(f"""
                    SELECT DISTINCT u.id, u.nome, u.email, u.cpf, u.foto, u.criado_em,
                           COALESCE(u.ativo, 1) AS ativo,
                           NULL AS academias_vinculadas
                    FROM usuarios u
                    INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                    WHERE ua.academia_id = %s
                    {sql_status}{sql_papel}
                    ORDER BY u.nome
                    LIMIT %s OFFSET %s
                """, (academia_id, por_pagina, offset))

            usuarios = cur.fetchall()

        # Indicadores do topo: retratam a academia/associação inteira, sem os
        # filtros da tela — se encolhessem junto com a busca deixariam de ser
        # referência para o que a listagem está mostrando.
        try:
            if modo_associacao and academia_id is None:
                _ids_stats = [ac["id"] for ac in academias] or [0]
                _ph_stats = ",".join(["%s"] * len(_ids_stats))
                _where_stats = f"ua.academia_id IN ({_ph_stats})"
                _params_stats = tuple(_ids_stats)
            else:
                _where_stats = "ua.academia_id = %s"
                _params_stats = (academia_id,)
            cur.execute(f"""
                SELECT COUNT(DISTINCT u.id) AS total,
                       COUNT(DISTINCT CASE WHEN COALESCE(u.ativo, 1) = 1 THEN u.id END) AS ativos,
                       COUNT(DISTINCT CASE WHEN COALESCE(u.ativo, 1) = 0 THEN u.id END) AS inativos,
                       COUNT(DISTINCT CASE WHEN u.cpf IS NULL OR u.cpf = '' THEN u.id END) AS cpf_pendente
                FROM usuarios u
                INNER JOIN usuarios_academias ua ON ua.usuario_id = u.id
                WHERE {_where_stats}
            """, _params_stats)
            stats_usuarios = cur.fetchone() or {}
        except Exception:
            stats_usuarios = {}

        # Anexar roles de cada usuário (uma única consulta)
        if usuarios:
            ids_usuarios = [u["id"] for u in usuarios]
            ph = ",".join(["%s"] * len(ids_usuarios))
            # Papéis DESTA academia (MM-14): na lista da academia A, quem é só
            # aluno dela não aparece como gestor por ser gestor na B.
            from utils.acesso_academia import sql_papel_na_academia as _papel_acad
            _papel_lista = _papel_acad("ru", str(int(academia_id))) if academia_id else ""
            cur.execute(
                f"""
                SELECT ru.usuario_id,
                       r.nome AS role_nome,
                       COALESCE(r.chave, LOWER(REPLACE(r.nome,' ','_'))) AS role_chave
                FROM roles_usuario ru
                JOIN roles r ON r.id = ru.role_id
                WHERE ru.usuario_id IN ({ph}){_papel_lista}
                GROUP BY ru.usuario_id, r.id, r.nome, r.chave
                ORDER BY r.nome
                """,
                tuple(ids_usuarios),
            )
            roles_por_usuario = {}
            for row in cur.fetchall():
                roles_por_usuario.setdefault(row["usuario_id"], []).append({
                    "nome": row["role_nome"],
                    "chave": (row["role_chave"] or "").lower(),
                })
            for u in usuarios:
                u["roles"] = roles_por_usuario.get(u["id"], [])

            # Último acesso (utils/ultimo_acesso.py).
            try:
                cur.execute(f"SELECT id, ultimo_acesso FROM usuarios WHERE id IN ({ph})", tuple(ids_usuarios))
                _ua = {r["id"]: r["ultimo_acesso"] for r in cur.fetchall()}
                for u in usuarios:
                    u["ultimo_acesso"] = _ua.get(u["id"])
            except Exception:
                pass

            # Acesso de cada gestor/professor nesta academia (MM-13): a lista
            # mostra quem é gestor principal e quem tem acesso restrito.
            try:
                from utils import acesso_academia as _acs
                if academia_id and _acs.tem_estrutura(cur):
                    cur.execute(
                        f"""SELECT ua.usuario_id, ua.gestor_principal, ua.acesso_financeiro, ua.acesso_academico,
                                   (SELECT COUNT(*) FROM usuario_academia_modalidade uam
                                     WHERE uam.usuario_id = ua.usuario_id AND uam.academia_id = ua.academia_id) AS n_mod
                            FROM usuarios_academias ua
                            WHERE ua.academia_id = %s AND ua.usuario_id IN ({ph})""",
                        (academia_id, *ids_usuarios))
                    _ac = {r["usuario_id"]: r for r in cur.fetchall()}
                    for u in usuarios:
                        chaves = {r["chave"] for r in u["roles"]}
                        v = _ac.get(u["id"])
                        if not v or not (chaves & {"gestor_academia", "professor"}):
                            continue
                        if v["gestor_principal"] and "gestor_academia" in chaves:
                            u["acesso_rotulo"] = "Gestor principal"
                        elif not v["acesso_financeiro"] or not v["acesso_academico"] or v["n_mod"]:
                            partes = []
                            if not v["acesso_financeiro"]:
                                partes.append("sem financeiro")
                            if not v["acesso_academico"]:
                                partes.append("sem acadêmico")
                            if v["n_mod"]:
                                partes.append(f"{v['n_mod']} modalidade{'s' if v['n_mod'] != 1 else ''}")
                            u["acesso_rotulo"] = "Acesso restrito: " + ", ".join(partes)
                        else:
                            u["acesso_rotulo"] = "Acesso total"
            except Exception:
                pass

    except Exception as e:
        flash(f"Erro ao carregar usuários: {e}", "danger")
        usuarios = []
        total = 0
        total_paginas = 1
        academia_nome = "Academia"
        associacao_nome = None
        academias = []
        academia_id = None
        modo_associacao = False
        stats_usuarios = {}
        papeis_opts = []
    finally:
        cur.close()
        conn.close()
    
    return render_template(
        "academia/lista_usuarios.html",
        usuarios=usuarios,
        stats_usuarios=stats_usuarios,
        papeis_opts=papeis_opts,
        papel_id=papel_id,
        por_pagina=por_pagina,
        academias=academias if modo_associacao else academias,
        academia_id=academia_id if not modo_associacao else (academia_id if academia_id else None),
        academia_nome=academia_nome,
        associacao_nome=associacao_nome,
        modo_associacao=modo_associacao,
        busca=busca,
        status_filtro=status_filtro,
        pagina_atual=page,
        total_paginas=total_paginas,
        total_usuarios=total,
    )


# =====================================================
# 🔹 Cadastro de Usuário na Academia
# =====================================================
@academia_bp.route("/usuarios/cadastro", methods=["GET", "POST"])
@login_required
def cadastro_usuario():
    """Cadastra novo usuário vinculado à academia."""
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
    
    back_url = request.args.get("next") or request.referrer or url_for("academia.lista_usuarios")
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    # Buscar roles disponíveis
    cur.execute("""
        SELECT id, nome, COALESCE(chave, LOWER(REPLACE(nome,' ','_'))) as chave 
        FROM roles 
        WHERE chave IN ('aluno', 'professor', 'gestor_academia', 'gestor_associacao', 'responsavel', 'visitante')
           OR nome IN ('Aluno', 'Professor', 'Gestor Academia', 'Gestor Associação', 'Responsável', 'Visitante')
        ORDER BY 
            CASE chave
                WHEN 'aluno' THEN 1
                WHEN 'professor' THEN 2
                WHEN 'gestor_academia' THEN 3
                WHEN 'gestor_associacao' THEN 4
                WHEN 'responsavel' THEN 5
                WHEN 'visitante' THEN 6
                ELSE 7
            END
    """)
    roles = cur.fetchall()
    
    # Buscar alunos para vínculo (aluno e responsavel)
    cur.execute(
        """SELECT id, nome, usuario_id FROM alunos WHERE id_academia = %s AND ativo = 1 AND status = 'ativo'
           ORDER BY nome""",
        (academia_id,),
    )
    todos_alunos = cur.fetchall()
    alunos_para_aluno = [a for a in todos_alunos if not a.get("usuario_id")]
    alunos_para_responsavel = todos_alunos
    
    if request.method == "POST":
        from blueprints.auth.routes import _so_digitos, _valida_cpf
        nome = (request.form.get("nome") or "").strip()
        email = (request.form.get("email") or "").strip()
        cpf = _so_digitos(request.form.get("cpf") or "")
        senha = (request.form.get("senha") or "").strip()
        roles_escolhidas = request.form.getlist("roles")
        academias_escolhidas = []

        # Processar academias selecionadas
        for x in request.form.getlist("academias"):
            try:
                aid = int(x)
                if aid == academia_id or any(ac["id"] == aid for ac in academias):
                    academias_escolhidas.append(aid)
            except (ValueError, TypeError):
                pass

        # Se não selecionou nenhuma, usar a academia atual
        if not academias_escolhidas:
            academias_escolhidas = [academia_id]

        def _render_form_back(msg, cat="danger"):
            flash(msg, cat)
            cur.close()
            conn.close()
            return render_template(
                "academia/cadastro_usuario.html",
                roles=roles,
                academias=academias,
                academia_id=academia_id,
                academia_fixa=len(academias) == 1,
                academia_nome_cadastro=academias[0]["nome"] if academias else "",
                alunos_para_aluno=alunos_para_aluno,
                alunos_para_responsavel=alunos_para_responsavel,
                back_url=back_url,
            )

        if not nome or not email or not cpf or not senha or not roles_escolhidas:
            return _render_form_back("Preencha todos os campos (incluindo CPF) e selecione ao menos uma Role.")

        if not _valida_cpf(cpf):
            return _render_form_back("CPF inválido. Verifique e tente novamente.")

        # Verificar se email já existe
        cur.execute("SELECT id FROM usuarios WHERE email = %s", (email,))
        if cur.fetchone():
            return _render_form_back("Já existe um usuário com este e-mail.")

        # Verificar se CPF já existe
        cur.execute("SELECT id FROM usuarios WHERE cpf = %s", (cpf,))
        if cur.fetchone():
            return _render_form_back("Já existe um usuário com este CPF.")

        try:
            senha_hash = generate_password_hash(senha)
            id_academia_principal = academias_escolhidas[0]

            # Buscar id_associacao e id_federacao da academia selecionada
            cur.execute("""
                SELECT ac.id_associacao, ass.id_federacao
                FROM academias ac
                LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
                WHERE ac.id = %s
            """, (id_academia_principal,))
            acad_info = cur.fetchone()
            id_associacao_usuario = acad_info.get("id_associacao") if acad_info else None
            id_federacao_usuario = acad_info.get("id_federacao") if acad_info else None

            # Criar usuário com id_federacao, id_associacao e CPF
            cur.execute(
                """INSERT INTO usuarios (nome, email, cpf, senha, id_academia, id_associacao, id_federacao)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (nome, email, cpf, senha_hash, id_academia_principal, id_associacao_usuario, id_federacao_usuario),
            )
            user_id = cur.lastrowid

            # Vincular roles — só as que quem cadastra pode atribuir.
            from utils.acesso_academia import inserir_papeis_novo_usuario, roles_atribuiveis
            _pode_dar = roles_atribuiveis(cur)
            # Papel de academia vale em cada academia escolhida (MM-14).
            inserir_papeis_novo_usuario(
                cur, user_id,
                [r for r in roles_escolhidas if str(r).isdigit() and int(r) in _pode_dar],
                academias_escolhidas)

            # Vincular academias
            for aid in academias_escolhidas:
                cur.execute(
                    "INSERT INTO usuarios_academias (usuario_id, academia_id) VALUES (%s, %s)",
                    (user_id, aid),
                )

            # Vincular aluno se role aluno está selecionada
            tem_role_aluno = any(
                r.get("chave") == "aluno" and str(r.get("id")) in roles_escolhidas
                for r in roles
            )
            aluno_vinculado_id = None
            if tem_role_aluno:
                aluno_id = request.form.get("aluno_id", type=int)
                if aluno_id:
                    cur.execute(
                        "UPDATE alunos SET usuario_id = %s, cpf = COALESCE(NULLIF(cpf,''), %s) WHERE id = %s AND id_academia = %s",
                        (user_id, cpf, aluno_id, academia_id),
                    )
                    aluno_vinculado_id = aluno_id
                else:
                    # Auto-vincular pelo CPF se houver aluno na academia com mesmo CPF.
                    cur.execute(
                        "SELECT id FROM alunos WHERE id_academia = %s "
                        "AND REGEXP_REPLACE(COALESCE(cpf,''), '[^0-9]', '') = %s "
                        "AND (usuario_id IS NULL OR usuario_id = 0) LIMIT 1",
                        (academia_id, cpf),
                    )
                    candidato = cur.fetchone()
                    if candidato:
                        cur.execute(
                            "UPDATE alunos SET usuario_id = %s WHERE id = %s",
                            (user_id, candidato["id"]),
                        )
                        aluno_vinculado_id = candidato["id"]
                # Se não vinculou a nenhum aluno existente, CRIA o registro de aluno
                # (senão o usuário fica com papel "Aluno" mas não aparece na lista de alunos).
                if aluno_vinculado_id is None:
                    cur.execute(
                        """INSERT INTO alunos (nome, email, telefone, cpf, usuario_id, id_academia,
                                               id_associacao, id_federacao, status, ativo, data_matricula)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'ativo',1,CURDATE())""",
                        (nome, email, (request.form.get("telefone") or None), cpf, user_id,
                         id_academia_principal, id_associacao_usuario, id_federacao_usuario),
                    )
                    aluno_vinculado_id = cur.lastrowid

            # Vincular responsável aos alunos selecionados
            tem_role_responsavel = any(
                r.get("chave") == "responsavel" and str(r.get("id")) in roles_escolhidas 
                for r in roles
            )
            if tem_role_responsavel:
                aluno_ids_responsavel = [int(x) for x in request.form.getlist("aluno_ids") if str(x).strip().isdigit()]
                # Só alunos desta academia: o id vinha do navegador, e um
                # "responsável" de aluno alheio lia ficha, mensalidades e presenças.
                from utils.alunos_academias import aluno_vinculado_a_academia
                aluno_ids_responsavel = [a for a in aluno_ids_responsavel
                                         if aluno_vinculado_a_academia(cur, a, academia_id)]
                for aid in aluno_ids_responsavel:
                    cur.execute(
                        "INSERT IGNORE INTO responsavel_alunos (usuario_id, aluno_id) VALUES (%s, %s)",
                        (user_id, aid),
                    )
            
            # Criar registro de professor se role professor está selecionada
            tem_role_professor = any(
                r.get("chave") == "professor" and str(r.get("id")) in roles_escolhidas 
                for r in roles
            )
            if tem_role_professor:
                cur.execute("SELECT id FROM professores WHERE usuario_id = %s", (user_id,))
                if not cur.fetchone():
                    cur.execute(
                        """
                        INSERT INTO professores (nome, email, telefone, usuario_id, id_academia, ativo)
                        VALUES (%s, %s, NULL, %s, %s, 1)
                        """,
                        (nome, email, user_id, id_academia_principal),
                    )
            
            # Criar registro de visitante se role visitante está selecionada
            tem_role_visitante = any(
                r.get("chave") == "visitante" and str(r.get("id")) in roles_escolhidas 
                for r in roles
            )
            if tem_role_visitante:
                cur.execute("SELECT id FROM visitantes WHERE usuario_id = %s", (user_id,))
                if not cur.fetchone():
                    cur.execute("SELECT aulas_experimentais_permitidas FROM academias WHERE id = %s", (id_academia_principal,))
                    acad_row = cur.fetchone()
                    limite_aulas = acad_row.get("aulas_experimentais_permitidas") if acad_row else None
                    cur.execute(
                        """
                        INSERT INTO visitantes (nome, email, telefone, usuario_id, id_academia, aulas_experimentais_permitidas, ativo)
                        VALUES (%s, %s, NULL, %s, %s, %s, 1)
                        """,
                        (nome, email, user_id, id_academia_principal, limite_aulas),
                    )
            
            conn.commit()
            flash("Usuário cadastrado com sucesso!", "success")
            redirect_url = request.form.get("next") or back_url
            cur.close()
            conn.close()
            return redirect(redirect_url)
            
        except Exception as e:
            conn.rollback()
            current_app.logger.error(f"Erro ao cadastrar usuário: {e}", exc_info=True)
            flash(f"Erro ao cadastrar usuário: {e}", "danger")
            cur.close()
            conn.close()
            return render_template(
                "academia/cadastro_usuario.html",
                roles=roles,
                academias=academias,
                academia_id=academia_id,
                academia_fixa=len(academias) == 1,
                academia_nome_cadastro=academias[0]["nome"] if academias else "",
                alunos_para_aluno=alunos_para_aluno,
                alunos_para_responsavel=alunos_para_responsavel,
                back_url=back_url,
            )
    
    cur.close()
    conn.close()
    
    return render_template(
        "academia/cadastro_usuario.html",
        roles=roles,
        academias=academias,
        academia_id=academia_id,
        academia_fixa=len(academias) == 1,
        academia_nome_cadastro=academias[0]["nome"] if academias else "",
        alunos_para_aluno=alunos_para_aluno,
        alunos_para_responsavel=alunos_para_responsavel,
        back_url=back_url,
    )


@academia_bp.route("/usuarios/api/alunos-para-vinculo/<int:academia_id>")
@login_required
def api_alunos_para_vinculo(academia_id):
    """API para buscar alunos disponíveis para vínculo (aluno e responsavel)."""
    ids = _get_academias_ids()
    if academia_id not in ids:
        return jsonify({"ok": False, "msg": "Sem permissão"}), 403
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, nome, usuario_id FROM alunos WHERE id_academia = %s AND ativo = 1 AND status = 'ativo'
               ORDER BY nome""",
            (academia_id,),
        )
        todos_alunos = cur.fetchall()
        disponiveis_aluno = [a for a in todos_alunos if not a.get("usuario_id")]
        cur.close()
        conn.close()
        return jsonify({
            "ok": True,
            "disponiveis_aluno": disponiveis_aluno,
            "alunos": todos_alunos,
        })
    except Exception as e:
        cur.close()
        conn.close()
        return jsonify({"ok": False, "msg": str(e)}), 500
