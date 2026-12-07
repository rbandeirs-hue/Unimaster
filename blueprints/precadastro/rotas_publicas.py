"""Páginas públicas do pré-cadastro: formulário, landing, matrícula, cupom,
pagamento e aula experimental. Mesmo blueprint do pré-cadastro."""
import os
import re
import base64
import uuid
from datetime import datetime, date, timedelta
from flask import render_template, request, redirect, url_for, flash, current_app, jsonify
from extensions import csrf
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    PRAZO_MATRICULA_DIAS, _aplicar_cupom, _resolver_academia_por_slug,
    _salvar_foto_precad_base64, _salvar_foto_precad_file, _slugify, bp_precadastro,
)


def _salvar_foto_visitante_file(file_storage, prefix="visitante"):
    """Salva foto de visitante em static/uploads/ (raiz) e retorna o nome do arquivo."""
    if not file_storage or not file_storage.filename:
        return None
    ext = os.path.splitext(file_storage.filename)[1].lower() or ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        return None
    filename = f"{prefix}_{uuid.uuid4().hex[:12]}{ext}"
    folder = os.path.join(current_app.root_path, "static", "uploads")
    os.makedirs(folder, exist_ok=True)
    file_storage.save(os.path.join(folder, filename))
    return filename


def _salvar_foto_visitante_base64(data_url, prefix="visitante"):
    """Salva foto base64 (câmera) de visitante em static/uploads/ (raiz)."""
    if not data_url or not data_url.startswith("data:"):
        return None
    try:
        encoded = data_url.split(",", 1)[1] if "," in data_url else data_url
        img_data = base64.b64decode(encoded)
    except Exception:
        return None
    filename = f"{prefix}_{uuid.uuid4().hex[:12]}.png"
    folder = os.path.join(current_app.root_path, "static", "uploads")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, filename), "wb") as f:
        f.write(img_data)
    return filename


@bp_precadastro.route("/matricula/<academia_slug>/validar-cupom", methods=["POST"])
@csrf.exempt
def validar_cupom_publico(academia_slug):
    """Valida um cupom (público, AJAX) e devolve o desconto/valor final em JSON."""
    ac = _resolver_academia_por_slug(academia_slug)
    if not ac:
        return jsonify({"valido": False, "mensagem": "Academia não encontrada."})
    codigo = (request.form.get("codigo") or request.json.get("codigo") if request.is_json else request.form.get("codigo")) or ""
    valor_base = ac.get("valor_matricula") or 0
    # Com turma escolhida, o cupom desconta da mensalidade dela (o mesmo valor
    # que a matrícula vai cobrar).
    turma_id = request.form.get("turma_id", type=int)
    if turma_id:
        from utils import turma_plano
        _c = get_db_connection(); _k = _c.cursor(dictionary=True)
        try:
            _t = next((t for t in turma_plano.opcoes(_k, ac["id"])["turmas"] if t["id"] == turma_id), None)
        finally:
            _k.close(); _c.close()
        if _t and _t.get("plano_valor") is not None:
            valor_base = float(_t["plano_valor"])
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        c, desc, final, msg = _aplicar_cupom(cur, ac["id"], codigo, valor_base)
    finally:
        cur.close(); conn.close()
    if not c:
        return jsonify({"valido": False, "mensagem": msg or "Cupom inválido."})
    return jsonify({
        "valido": True, "desconto": desc, "valor_final": final,
        "valor_original": float(valor_base or 0),
        "mensagem": f"Cupom aplicado: desconto de R$ {desc:.2f}.",
    })


@bp_precadastro.route("/form/<academia_slug>", methods=["GET", "POST"])
@csrf.exempt
def form_publico(academia_slug):
    """Formulário público de pré-cadastro — sem login. URL usa nome da academia."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, nome, slug FROM academias WHERE slug = %s", (academia_slug,))
    ac = cur.fetchone()
    if not ac and academia_slug.isdigit():
        cur.execute("SELECT id, nome, slug FROM academias WHERE id = %s", (int(academia_slug),))
        ac = cur.fetchone()
    cur.close()
    conn.close()
    if not ac:
        return "<h1>Academia não encontrada</h1>", 404

    academia_id = ac["id"]
    academia_nome = ac.get("nome", "")
    academia_slug = ac.get("slug") or ""
    if not academia_slug:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        base_slug = _slugify(academia_nome) or "academia"
        academia_slug = base_slug
        n = 1
        while True:
            cur.execute("SELECT id FROM academias WHERE slug = %s AND id != %s", (academia_slug, academia_id))
            if cur.fetchone() is None:
                break
            academia_slug = f"{base_slug}-{n}"
            n += 1
        cur.execute("UPDATE academias SET slug = %s WHERE id = %s", (academia_slug, academia_id))
        conn.commit()
        cur.close()
        conn.close()

    # Modalidades, turmas e faixas da academia: o candidato escolhe a
    # modalidade e só vê o que é dela (antes vinham as faixas de todas as
    # modalidades do sistema misturadas, e nenhuma turma).
    from utils import turma_plano
    conn_op = get_db_connection()
    cur_op = conn_op.cursor(dictionary=True)
    try:
        op = turma_plano.opcoes(cur_op, academia_id)
    except Exception as e:
        current_app.logger.warning("Pré-cadastro: não foi possível listar modalidades/turmas: %s", e)
        op = {"modalidades": [], "turmas": [], "graduacoes": []}
    finally:
        cur_op.close()
        conn_op.close()
    graduacoes = op["graduacoes"]
    travada = turma_plano.modalidade_do_link(op, request.args.get("modalidade"))

    def _render_form(form_data, sucesso=False):
        _logo_url = None
        try:
            from utils.contexto_logo import buscar_logo_url
            _logo_url = buscar_logo_url("academia", academia_id)
        except Exception:
            _logo_url = None
        _sel = form_data.getlist("modalidade_ids") if hasattr(form_data, "getlist") else []
        return render_template(
            "precadastro/form_publico.html",
            academia_id=academia_id,
            academia_nome=academia_nome,
            academia_slug=academia_slug,
            form=form_data,
            sucesso=sucesso,
            graduacoes=graduacoes,
            logo_url=_logo_url,
            op=op, travada=travada,
            sel_mods=[int(x) for x in _sel if str(x).isdigit()],
            sel_turma=(form_data.get("turma_id") if form_data else None),
        )

    if request.method == "POST":
        form = request.form
        nome = (form.get("nome") or "").strip()
        if not nome:
            flash("Nome é obrigatório.", "danger")
            return _render_form(form, sucesso=False)
        graduacao_id_raw = (form.get("graduacao_id") or "").strip()
        graduacao_id = int(graduacao_id_raw) if graduacao_id_raw.isdigit() else None
        mods_escolhidas, turma_escolhida, erro_mod = turma_plano.ler_escolha(form, op)
        if erro_mod:
            flash(erro_mod, "danger")
            return _render_form(form, sucesso=False)
        email = (form.get("email") or "").strip() or None
        if not email:
            flash("E-mail é obrigatório (será usado para recuperação de senha).", "danger")
            return _render_form(form, sucesso=False)
        telefone = (form.get("telefone") or "").strip() or None
        # Telefone é obrigatório: é por ele que as credenciais de acesso chegam
        # ao responsável por WhatsApp quando a promoção acontece.
        if not telefone or len(re.sub(r"\D", "", telefone)) not in (10, 11):
            flash("Telefone é obrigatório — informe DDD + número.", "danger")
            return _render_form(form, sucesso=False)
        data_nascimento = form.get("data_nascimento") or None
        sexo = (form.get("sexo") or "").strip() or None
        cpf = (form.get("cpf") or "").strip() or None
        observacoes = (form.get("observacoes") or "").strip() or None
        acesso_sistema = (form.get("acesso_sistema") or "aluno").strip()
        responsavel_eh_proprio = 1 if form.get("responsavel_eh_proprio") == "1" else 0
        email_acesso = (form.get("email_acesso") or "").strip() or None

        # E-mail pode repetir entre cadastros (regra do negócio: usado apenas para recuperação).
        # A unicidade é apenas no CPF do aluno (que vira o login). O CPF do responsável
        # financeiro pode aparecer em vários cadastros (1 responsável → N alunos).

        resp_nome = (form.get("responsavel_financeiro_nome") or "").strip() or None
        resp_cpf = (form.get("responsavel_financeiro_cpf") or "").strip() or None
        if responsavel_eh_proprio:
            resp_nome = nome
            resp_cpf = cpf

        # Validação: pelo menos um CPF (do aluno OU do responsável financeiro) é obrigatório
        from blueprints.auth.routes import _so_digitos, _valida_cpf
        cpf_aluno_digits = _so_digitos(cpf or "")
        cpf_resp_digits = _so_digitos(resp_cpf or "")
        if not cpf_aluno_digits and not cpf_resp_digits:
            flash(
                "Informe o CPF do aluno OU o CPF do responsável financeiro. "
                "É necessário ao menos um deles para gerar o login do sistema.",
                "danger",
            )
            return _render_form(form, sucesso=False)
        if cpf_aluno_digits and not _valida_cpf(cpf_aluno_digits):
            flash("CPF do aluno inválido. Verifique e tente novamente.", "danger")
            return _render_form(form, sucesso=False)
        if cpf_resp_digits and not _valida_cpf(cpf_resp_digits):
            flash("CPF do responsável financeiro inválido. Verifique e tente novamente.", "danger")
            return _render_form(form, sucesso=False)

        # Unicidade APENAS do CPF do aluno (será o login). O CPF do responsável financeiro
        # pode repetir entre cadastros (1 responsável → vários alunos).
        if cpf_aluno_digits:
            conn_check = get_db_connection()
            cur_check = conn_check.cursor(dictionary=True)
            try:
                cur_check.execute(
                    "SELECT id FROM pre_cadastro "
                    "WHERE REGEXP_REPLACE(COALESCE(cpf,''), '[^0-9]', '') = %s",
                    (cpf_aluno_digits,),
                )
                if cur_check.fetchone():
                    flash(
                        "Já existe um pré-cadastro com este CPF de aluno. "
                        "O CPF é o login do sistema e não pode se repetir.",
                        "danger",
                    )
                    return _render_form(form, sucesso=False)
                cur_check.execute("SELECT id FROM usuarios WHERE cpf = %s", (cpf_aluno_digits,))
                if cur_check.fetchone():
                    flash(
                        "Este CPF já está em uso por um usuário do sistema. "
                        "Não é possível criar outro cadastro com o mesmo CPF.",
                        "danger",
                    )
                    return _render_form(form, sucesso=False)
            finally:
                cur_check.close()
                conn_check.close()

        foto_filename = None
        foto_dataurl = (form.get("foto") or "").strip()
        foto_file = request.files.get("foto_arquivo")
        if foto_dataurl.startswith("data:"):
            foto_filename = _salvar_foto_precad_base64(foto_dataurl, "precad")
        elif foto_file and foto_file.filename:
            foto_filename = _salvar_foto_precad_file(foto_file, "precad")

        if not foto_filename:
            flash("A foto do aluno é obrigatória. Use a câmera ou envie uma imagem.", "danger")
            return _render_form(form, sucesso=False)

        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute("SHOW COLUMNS FROM pre_cadastro LIKE 'acesso_sistema'")
            tem_acesso = cur.fetchone() is not None
            cur.execute("SHOW COLUMNS FROM pre_cadastro LIKE 'graduacao_id'")
            tem_graduacao = cur.fetchone() is not None
            cur.close()
        except Exception:
            tem_acesso = False
            tem_graduacao = False

        cur = conn.cursor()
        try:
            aula_experimental = 1 if form.get("aula_experimental") in ("1", "on", "true", "True") else 0
            colunas = [
                "academia_id", "nome", "email", "telefone", "data_nascimento", "sexo", "cpf",
                "observacoes", "foto", "responsavel_financeiro_nome", "responsavel_financeiro_cpf",
                "aula_experimental", "origem",
            ]
            valores = [
                academia_id, nome, email, telefone, data_nascimento, sexo, cpf,
                observacoes, foto_filename, resp_nome, resp_cpf,
                aula_experimental, ("aula_experimental" if aula_experimental else "precadastro"),
            ]
            if tem_graduacao:
                colunas.append("graduacao_id")
                valores.append(graduacao_id)
            # Modalidade e turma escolhidas: a promoção a aluno já parte delas.
            colunas.extend(["modalidades_ids", "TurmaID"])
            valores.extend([",".join(str(m) for m in mods_escolhidas) or None,
                            turma_escolhida["id"] if turma_escolhida else None])
            if tem_acesso:
                colunas.extend(["acesso_sistema", "responsavel_eh_proprio", "email_acesso"])
                valores.extend([acesso_sistema, responsavel_eh_proprio, email_acesso])
            placeholders = ", ".join(["%s"] * len(colunas))
            cur.execute(
                f"INSERT INTO pre_cadastro ({', '.join(colunas)}) VALUES ({placeholders})",
                tuple(valores),
            )
            conn.commit()
            cur.close()
            conn.close()
            return _render_form({}, sucesso=True)
        except Exception as e:
            conn.rollback()
            cur.close()
            conn.close()
            msg = str(e)
            if "Duplicate entry" in msg and (
                "responsavel_financeiro" in msg.lower() or "financeiro_cpf" in msg.lower()
            ):
                flash(
                    "O banco ainda impede repetir o CPF do responsável financeiro. "
                    "Execute no servidor: .venv/bin/python migrations/executar_drop_unique_responsavel_financeiro_cpf.py",
                    "danger",
                )
            else:
                flash(f"Erro ao salvar: {e}", "danger")

    return _render_form(request.form, sucesso=False)


@bp_precadastro.route("/inicio/<academia_slug>")
def landing(academia_slug):
    """Landing page pública da academia: modalidades, horários, localização e
    CTAs para matrícula e aula experimental. Uma página por academia."""
    ac = _resolver_academia_por_slug(academia_slug)
    if not ac:
        return "<h1>Academia não encontrada</h1>", 404
    academia_id = ac["id"]
    slug = ac.get("slug") or str(academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute(
        """SELECT nome, cidade, uf, email, telefone, cep, rua, numero, complemento, bairro
           FROM academias WHERE id = %s""",
        (academia_id,),
    )
    info = cur.fetchone() or {}

    # Turmas (horários de treino)
    cur.execute(
        """SELECT Nome AS nome, DiasHorario, IdadeMin, IdadeMax, Professor,
                  dias_semana, hora_inicio, hora_fim
           FROM turmas WHERE id_academia = %s
           ORDER BY hora_inicio IS NULL, hora_inicio, Nome""",
        (academia_id,),
    )
    turmas = cur.fetchall()
    for t in turmas:
        # Horário legível: usa DiasHorario, senão monta de dias_semana + horas
        horario = (t.get("DiasHorario") or "").strip()
        if not horario:
            partes = []
            if t.get("dias_semana"):
                partes.append(str(t["dias_semana"]))
            hi, hf = t.get("hora_inicio"), t.get("hora_fim")
            if hi:
                partes.append(f"{str(hi)[:5]}" + (f"–{str(hf)[:5]}" if hf else ""))
            horario = " · ".join(partes)
        t["horario_txt"] = horario
        faixa = []
        if t.get("IdadeMin"):
            faixa.append(f"{t['IdadeMin']}")
        if t.get("IdadeMax"):
            faixa.append(f"{t['IdadeMax']}")
        t["idade_txt"] = (" a ".join(faixa) + " anos") if faixa else ""

    # Modalidades ofertadas
    cur.execute(
        """SELECT m.nome FROM modalidade m
           INNER JOIN academia_modalidades am ON am.modalidade_id = m.id
           WHERE am.academia_id = %s AND m.ativo = 1 ORDER BY m.nome""",
        (academia_id,),
    )
    modalidades = [r["nome"] for r in cur.fetchall()]
    cur.close()
    conn.close()

    logo_url = None
    try:
        from utils.contexto_logo import buscar_logo_url
        logo_url = buscar_logo_url("academia", academia_id)
    except Exception:
        logo_url = None

    # Endereço para mapa / exibição
    endereco_partes = [p for p in [info.get("rua"), info.get("numero"), info.get("bairro"),
                                   info.get("cidade"), info.get("uf")] if p]
    endereco_txt = ", ".join(str(p) for p in endereco_partes)
    mapa_query = endereco_txt or f"{info.get('cidade','')} {info.get('uf','')}".strip()

    return render_template(
        "precadastro/landing.html",
        academia_nome=info.get("nome") or ac.get("nome"),
        info=info, turmas=turmas, modalidades=modalidades, logo_url=logo_url,
        endereco_txt=endereco_txt, mapa_query=mapa_query,
        link_matricula=url_for("precadastro.matricula_publica", academia_slug=slug, _external=True),
        link_aula=url_for("precadastro.aula_experimental_publica", academia_slug=slug, _external=True),
        link_precadastro=url_for("precadastro.form_publico", academia_slug=slug, _external=True),
    )


@bp_precadastro.route("/matricula/<academia_slug>", methods=["GET", "POST"])
@csrf.exempt
def matricula_publica(academia_slug):
    """Formulário público de MATRÍCULA — sem login. Ao enviar, gera a cobrança da
    matrícula (link/QR pelo gateway configurado) ou, sem gateway, mostra o valor para
    pagamento avulso."""
    ac = _resolver_academia_por_slug(academia_slug)
    if not ac:
        return "<h1>Academia não encontrada</h1>", 404
    academia_id = ac["id"]
    academia_nome = ac.get("nome", "")
    academia_slug = ac.get("slug") or str(academia_id)
    valor_matricula = ac.get("valor_matricula")

    # Modalidade e turma: a matrícula cobra a mensalidade da turma escolhida
    # (plano da turma). Turma sem plano cai no valor fixo da academia.
    from utils import turma_plano
    _cop = get_db_connection(); _ccop = _cop.cursor(dictionary=True)
    try:
        op = turma_plano.opcoes(_ccop, academia_id)
    except Exception:
        op = {"modalidades": [], "turmas": [], "graduacoes": []}
    finally:
        _ccop.close(); _cop.close()
    travada = turma_plano.modalidade_do_link(op, request.args.get("modalidade"))
    turma_link = request.args.get("turma", type=int)
    tem_valor = bool(valor_matricula) or any(t.get("plano_valor") for t in op["turmas"])

    def _valor_da_turma(turma):
        if turma and turma.get("plano_valor") is not None:
            return float(turma["plano_valor"])
        return float(valor_matricula or 0)

    # Cupons visíveis para o aluno (ativos, dentro da vigência, marcados para mostrar)
    cupons_visiveis = []
    try:
        _cn = get_db_connection(); _ccur = _cn.cursor(dictionary=True)
        _ccur.execute(
            """SELECT codigo, tipo, valor, validade_fim, uso, usos FROM cupons_matricula
               WHERE id_academia=%s AND ativo=1 AND mostrar_form=1
                 AND (validade_inicio IS NULL OR validade_inicio <= CURDATE())
                 AND (validade_fim IS NULL OR validade_fim >= CURDATE())
                 AND NOT (uso='unico' AND usos >= 1)
               ORDER BY criado_em DESC""",
            (academia_id,),
        )
        cupons_visiveis = _ccur.fetchall()
        _ccur.close(); _cn.close()
    except Exception:
        cupons_visiveis = []

    _logo_mat = None
    try:
        from utils.contexto_logo import buscar_logo_url
        _logo_mat = buscar_logo_url("academia", academia_id)
    except Exception:
        _logo_mat = None

    def _render(form_data=None, resultado=None):
        return render_template(
            "precadastro/matricula_publica.html",
            academia_id=academia_id, academia_nome=academia_nome, academia_slug=academia_slug,
            valor_matricula=valor_matricula, form=form_data or {}, resultado=resultado,
            op=op, travada=travada, tem_valor=tem_valor,
            sel_mods=[int(x) for x in (form_data.getlist("modalidade_ids")
                                       if hasattr(form_data, "getlist") else []) if str(x).isdigit()],
            sel_turma=((form_data or {}).get("turma_id") if form_data else turma_link),
            cupons_visiveis=cupons_visiveis, logo_url=_logo_mat,
        )

    if request.method != "POST":
        return _render()

    from blueprints.auth.routes import _so_digitos, _valida_cpf
    form = request.form
    nome = (form.get("nome") or "").strip()
    data_nascimento = form.get("data_nascimento") or None
    sexo = (form.get("sexo") or "").strip() or None
    email = (form.get("email") or "").strip() or None
    telefone = (form.get("telefone") or "").strip() or None
    cep = (form.get("cep") or "").strip() or None
    numero = (form.get("numero") or "").strip() or None
    complemento = (form.get("complemento") or "").strip() or None
    rua = (form.get("rua") or "").strip() or None
    bairro = (form.get("bairro") or "").strip() or None
    cidade = (form.get("cidade") or "").strip() or None
    proprio = 1 if form.get("responsavel_eh_proprio") == "1" else 0
    resp_nome = (form.get("responsavel_financeiro_nome") or "").strip() or None
    resp_cpf_raw = (form.get("responsavel_financeiro_cpf") or "").strip()
    resp_cpf_digits = _so_digitos(resp_cpf_raw)
    if proprio:
        resp_nome = nome
    cpf_aluno = resp_cpf_raw if proprio else None  # se próprio aluno, o CPF informado é o do aluno

    # Validações
    if not nome:
        flash("Informe o nome completo do aluno.", "danger")
        return _render(form)
    if not resp_cpf_digits or not _valida_cpf(resp_cpf_digits):
        flash("Informe um CPF válido do responsável financeiro (ou marque 'próprio aluno').", "danger")
        return _render(form)
    if not resp_nome:
        flash("Informe o nome do responsável financeiro (ou marque 'próprio aluno').", "danger")
        return _render(form)
    # O celular é o único canal da cobrança e dos lembretes, e é ele que vira o
    # telefone do aluno quando a matrícula é aprovada. Sem ele o cadastro nasce mudo.
    if not telefone or len(re.sub(r"\D", "", telefone)) not in (10, 11):
        flash("Informe o celular do responsável financeiro — DDD + número.", "danger")
        return _render(form)
    # E-mail é por onde sai o recibo da matrícula e o acesso do aluno.
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        flash("Informe um e-mail válido — é para onde vai o recibo da matrícula.", "danger")
        return _render(form)

    mods_escolhidas, turma_escolhida, erro_mod = turma_plano.ler_escolha(
        form, op, exigir_turma=bool(op["turmas"]))
    if erro_mod:
        flash(erro_mod, "danger")
        return _render(form)

    # Cupom de desconto (opcional)
    cupom_codigo = (form.get("cupom") or "").strip().upper() or None
    valor_base = _valor_da_turma(turma_escolhida)
    valor_final = valor_base
    desconto = 0.0
    cupom_obj = None
    if cupom_codigo:
        _cn = get_db_connection(); _ccur = _cn.cursor(dictionary=True)
        try:
            cupom_obj, desconto, valor_final, _msg = _aplicar_cupom(_ccur, academia_id, cupom_codigo, valor_base)
        finally:
            _ccur.close(); _cn.close()
        if not cupom_obj:
            flash(_msg or "Cupom inválido.", "danger")
            return _render(form)

    # Insere o pré-cadastro
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """INSERT INTO pre_cadastro
               (academia_id, nome, email, telefone, data_nascimento, sexo, cpf,
                responsavel_financeiro_nome, responsavel_financeiro_cpf,
                matricula_valor, matricula_valor_original, matricula_desconto, matricula_cupom,
                matricula_vencimento,
                cep, numero, complemento, rua, bairro, cidade, modalidades_ids, TurmaID, origem)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'matricula')""",
            (academia_id, nome, email, telefone, data_nascimento, sexo, cpf_aluno,
             resp_nome, resp_cpf_raw,
             valor_final, valor_base, desconto, (cupom_codigo if cupom_obj else None),
             # Prazo para pagar a matrícula. É esta data que coloca a matrícula na
             # régua de cobrança: sem ela não há "faltam 3 dias" nem "venceu há 10".
             date.today() + timedelta(days=PRAZO_MATRICULA_DIAS),
             cep, numero, complemento, rua, bairro, cidade,
             ",".join(str(m) for m in mods_escolhidas) or None,
             turma_escolhida["id"] if turma_escolhida else None),
        )
        precad_id = cur.lastrowid
        # Consome o cupom (registra uso — para uso único, bloqueia reutilização)
        if cupom_obj:
            cur.execute("UPDATE cupons_matricula SET usos = usos + 1 WHERE id=%s", (cupom_obj["id"],))
        conn.commit()
    except Exception as e:
        conn.rollback()
        cur.close(); conn.close()
        current_app.logger.error(f"Matrícula: erro ao salvar pré-cadastro: {e}", exc_info=True)
        flash("Erro ao salvar os dados. Tente novamente.", "danger")
        return _render(form)
    cur.close(); conn.close()

    # Gera a cobrança da matrícula (gateway) ou marca avulso
    resultado = {"avulso": True, "valor": valor_final, "valor_original": valor_base,
                 "desconto": desconto, "cupom": cupom_codigo if cupom_obj else None,
                 "academia_nome": academia_nome}
    try:
        from blueprints.financeiro.routes import gerar_cobranca_matricula
        _endereco = {"cep": cep, "street": rua, "neighborhood": bairro, "number": numero}
        r = gerar_cobranca_matricula(
            academia_id, nome=resp_nome or nome, cpf=resp_cpf_digits, email=email,
            telefone=telefone, valor=valor_final, precad_id=precad_id,
            descricao=f"Matrícula - {nome}", endereco=_endereco,
        )
        if r:
            qr = r.get("pix_qrcode")
            # InfinitePay devolve link sem QR PIX → gera QR do link
            if not qr and r.get("boleto_url"):
                try:
                    from utils.qrcode_util import gerar_qr_base64
                    qr = gerar_qr_base64(r.get("boleto_url"))
                except Exception:
                    qr = None
            conn = get_db_connection(); cur = conn.cursor()
            cur.execute(
                """UPDATE pre_cadastro SET matricula_gateway=%s, matricula_payment_id=%s,
                       matricula_link=%s, matricula_qrcode=%s, matricula_copia_cola=%s, matricula_status='pendente'
                   WHERE id=%s""",
                (r.get("gateway"), r.get("payment_id"), r.get("boleto_url"), qr, r.get("pix_copia_cola"), precad_id),
            )
            conn.commit(); cur.close(); conn.close()
            resultado = {
                "avulso": False, "valor": valor_final, "valor_original": valor_base,
                "desconto": desconto, "cupom": cupom_codigo if cupom_obj else None,
                "academia_nome": academia_nome,
                "gateway": r.get("gateway"), "link": r.get("boleto_url"),
                "qrcode": qr, "copia_cola": r.get("pix_copia_cola"), "tipo": r.get("tipo"),
            }
            # Envia o link de pagamento por e-mail ao responsável financeiro
            if email and r.get("boleto_url"):
                try:
                    from utils.email_utils import enviar_email_link_pagamento
                    enviar_email_link_pagamento(email, resp_nome or nome, academia_nome,
                                                r.get("boleto_url"), valor_final, r.get("pix_copia_cola"))
                except Exception as _e:
                    current_app.logger.error(f"Matrícula: envio de e-mail falhou (precad {precad_id}): {_e}")
    except Exception as e:
        current_app.logger.error(f"Matrícula: cobrança online falhou (precad {precad_id}): {e}")
        # cai no avulso

    # Confirmação de matrícula no WhatsApp (responsável financeiro)
    try:
        from utils.whatsapp_lembretes import enviar_evento
        enviar_evento(academia_id, "matricula", telefone, {
            "nome": (resp_nome or nome or "").split(" ")[0],
            "aluno": nome,
            "valor": (f"R$ {float(valor_final):.2f}".replace(".", ",")) if valor_final else "",
            "link": _link_curto_matricula(precad_id) or (resultado.get("link") or ""),
            "academia": academia_nome,
        })
    except Exception:
        pass

    return _render(form, resultado=resultado)


def _token_curto_matricula(precad_id):
    import hmac, hashlib
    secret = (current_app.secret_key or "unimaster").encode()
    return hmac.new(secret, f"matricula-{precad_id}".encode(), hashlib.sha256).hexdigest()[:10]


def _link_curto_matricula(precad_id):
    """URL curta e pública que redireciona para o link de pagamento do gateway.
    Evita mandar no WhatsApp/e-mail o link gigante (ex.: InfinitePay com ~450 chars)."""
    try:
        return url_for("precadastro.pagar_matricula", precad_id=precad_id,
                       t=_token_curto_matricula(precad_id), _external=True)
    except Exception:
        return None


@bp_precadastro.route("/pg/<int:precad_id>/<t>")
def pagar_matricula(precad_id, t):
    """Redirect curto (público) -> link de pagamento da matrícula. Token HMAC evita
    enumeração por id. Usado nas mensagens de WhatsApp/e-mail."""
    import hmac
    if not hmac.compare_digest(str(t), _token_curto_matricula(precad_id)):
        return ("Link inválido.", 404)
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT matricula_link FROM pre_cadastro WHERE id=%s", (precad_id,))
        row = cur.fetchone()
    finally:
        cur.close(); conn.close()
    link = (row or {}).get("matricula_link") if row else None
    if not link:
        return ("Cobrança não encontrada.", 404)
    return redirect(link)


@bp_precadastro.route("/aula-experimental/<academia_slug>", methods=["GET", "POST"])
@csrf.exempt
def aula_experimental_publica(academia_slug):
    """Formulário público para a pessoa solicitar uma aula experimental — sem login.
    Cria um visitante (sem usuário) e registra a aula experimental pendente de aprovação."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)

    cur.execute("SELECT id, nome, slug FROM academias WHERE slug = %s", (academia_slug,))
    ac = cur.fetchone()
    if not ac and academia_slug.isdigit():
        cur.execute("SELECT id, nome, slug FROM academias WHERE id = %s", (int(academia_slug),))
        ac = cur.fetchone()
    if not ac:
        cur.close()
        conn.close()
        return "<h1>Academia não encontrada</h1>", 404

    academia_id = ac["id"]
    academia_nome = ac.get("nome", "")
    academia_slug = ac.get("slug") or str(academia_id)

    # Turmas disponíveis da academia
    cur.execute(
        """
        SELECT t.TurmaID AS turma_id, t.Nome AS turma_nome, t.DiasHorario,
               t.IdadeMin, t.IdadeMax, t.dias_semana
        FROM turmas t
        WHERE t.id_academia = %s
        ORDER BY t.Nome
        """,
        (academia_id,),
    )
    turmas = cur.fetchall()
    # Modalidade de cada turma, para o visitante filtrar pela que quer experimentar.
    from utils import turma_plano
    op = turma_plano.opcoes(cur, academia_id)
    _mods_turma = {t["id"]: t["modalidades"] for t in op["turmas"]}
    for t in turmas:
        t["modalidades"] = _mods_turma.get(t["turma_id"], [])
    travada = turma_plano.modalidade_do_link(op, request.args.get("modalidade"))

    _logo_ae = None
    try:
        from utils.contexto_logo import buscar_logo_url
        _logo_ae = buscar_logo_url("academia", academia_id)
    except Exception:
        _logo_ae = None

    def _render(form_data=None, sucesso=False):
        cur.close()
        conn.close()
        return render_template(
            "precadastro/aula_experimental_publica.html",
            academia_nome=academia_nome,
            academia_slug=academia_slug,
            turmas=turmas,
            op=op, travada=travada, sel_mods=[], sel_turma=None,
            form=form_data or {},
            sucesso=sucesso,
            logo_url=_logo_ae,
        )

    if request.method == "POST":
        nome = (request.form.get("nome") or "").strip()
        email = (request.form.get("email") or "").strip() or None
        telefone = (request.form.get("telefone") or "").strip() or None
        data_nascimento = (request.form.get("data_nascimento") or "").strip() or None
        turma_id = request.form.get("turma_id", type=int)
        data_aula = (request.form.get("data_aula") or "").strip()

        if not nome or not telefone or not turma_id or not data_aula:
            flash("Preencha nome, telefone, turma e a data desejada.", "danger")
            return _render(request.form)

        # Foto é obrigatória
        foto_filename = None
        foto_dataurl = (request.form.get("foto") or "").strip()
        foto_file = request.files.get("foto_arquivo")
        if foto_dataurl.startswith("data:"):
            foto_filename = _salvar_foto_visitante_base64(foto_dataurl)
        elif foto_file and foto_file.filename:
            foto_filename = _salvar_foto_visitante_file(foto_file)
        if not foto_filename:
            flash("A foto é obrigatória. Tire uma foto ou envie uma imagem.", "danger")
            return _render(request.form)

        try:
            data_aula_obj = datetime.strptime(data_aula, "%Y-%m-%d").date()
            if data_aula_obj < date.today():
                flash("Não é possível solicitar aula para uma data passada.", "danger")
                return _render(request.form)
        except Exception:
            flash("Data inválida.", "danger")
            return _render(request.form)

        # Turma precisa ser da academia
        turma_sel = next((t for t in turmas if t["turma_id"] == turma_id), None)
        if not turma_sel:
            flash("Turma inválida.", "danger")
            return _render(request.form)

        # A data precisa cair num dia de treino da turma (dias_semana: 0=Dom..6=Sáb)
        dias_raw = str(turma_sel.get("dias_semana") or "")
        dias_turma = {int(x) for x in dias_raw.replace(";", ",").split(",") if x.strip().isdigit()}
        if dias_turma:
            nomes = ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"]
            if (data_aula_obj.isoweekday() % 7) not in dias_turma:
                permitidos = ", ".join(nomes[d] for d in sorted(dias_turma))
                flash(f"A turma '{turma_sel['turma_nome']}' treina apenas: {permitidos}. Escolha uma dessas datas.", "danger")
                return _render(request.form)

        try:
            cur.execute(
                "SELECT aulas_experimentais_permitidas FROM academias WHERE id = %s",
                (academia_id,),
            )
            acad_cfg = cur.fetchone() or {}
            limite_aulas = acad_cfg.get("aulas_experimentais_permitidas")

            # Cria o visitante (sem usuário — é um lead público)
            cur.execute(
                """
                INSERT INTO visitantes (nome, email, telefone, data_nascimento, foto, usuario_id,
                                        id_academia, aulas_experimentais_permitidas, ativo)
                VALUES (%s, %s, %s, %s, %s, NULL, %s, %s, 1)
                """,
                (nome, email, telefone, data_nascimento or None, foto_filename, academia_id, limite_aulas),
            )
            visitante_id = cur.lastrowid

            # Registra a aula experimental (pendente de aprovação)
            cur.execute(
                """
                INSERT INTO aulas_experimentais (visitante_id, turma_id, data_aula, presente, aprovado, observacoes, registrado_por)
                VALUES (%s, %s, %s, 0, 0, %s, NULL)
                """,
                (visitante_id, turma_id, data_aula, "Solicitado via link público de aula experimental"),
            )

            cur.execute(
                "INSERT IGNORE INTO visitante_turmas (visitante_id, turma_id, data_inscricao) VALUES (%s, %s, %s)",
                (visitante_id, turma_id, date.today()),
            )
            conn.commit()
        except Exception as e:
            conn.rollback()
            current_app.logger.error(f"Erro na solicitação pública de aula experimental: {e}", exc_info=True)
            flash("Ocorreu um erro ao registrar sua solicitação. Tente novamente.", "danger")
            return _render(request.form)

        return _render(sucesso=True)

    return _render(request.form)
