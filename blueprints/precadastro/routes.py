# ======================================================
# Pré-cadastro — listagem, formulário público e promover
# ======================================================
import os
import re
import base64
import unicodedata
import uuid
from datetime import datetime, date, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, current_app, jsonify
from flask_login import login_required, current_user
from extensions import csrf
from config import get_db_connection
from math import ceil
from werkzeug.security import generate_password_hash
from urllib.parse import quote

from utils.permissoes import somente_gestao
# Segurança (open redirect): referrer só como caminho relativo do site.
from blueprints.usuarios.routes import _referrer_seguro
# Dias para pagar a matrícula, contados da inscrição. É o vencimento que a
# régua de cobrança usa para saber quando avisar.
PRAZO_MATRICULA_DIAS = 3

bp_precadastro = Blueprint("precadastro", __name__, url_prefix="/precadastro")


# Aluno, responsável e visitante não entram aqui nem digitando a URL:
# a maioria destas rotas tinha só `@login_required`.
bp_precadastro.before_request(somente_gestao())

def _slugify(nome):
    """Converte nome em slug URL-amigável: 'Academia Judô Centro' -> 'academia-judo-centro'."""
    if not nome:
        return ""
    s = unicodedata.normalize("NFD", str(nome))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = s.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[-\s]+", "-", s)
    return s.strip("-") or "academia"

UPLOAD_PRECAD = "precadastro"


def _salvar_foto_precad_file(file_storage, prefix):
    """Salva foto de upload em static/uploads/precadastro/."""
    if not file_storage or not file_storage.filename:
        return None
    ext = os.path.splitext(file_storage.filename)[1].lower() or ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        return None
    filename = f"{prefix}_{uuid.uuid4().hex[:12]}{ext}"
    folder = os.path.join(current_app.root_path, "static", "uploads", UPLOAD_PRECAD)
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, filename)
    file_storage.save(filepath)
    return filename


def _salvar_foto_precad_base64(data_url, prefix):
    """Salva foto base64 (câmera) em static/uploads/precadastro/."""
    if not data_url:
        return None
    try:
        if "," in data_url:
            _, encoded = data_url.split(",", 1)
        else:
            encoded = data_url
        img_data = base64.b64decode(encoded)
    except Exception:
        return None
    # Sufixo aleatório: a pasta é pública e data/hora se adivinha.
    import uuid
    filename = f"{prefix}_{datetime.now().strftime('%Y%m%d')}_{uuid.uuid4().hex[:16]}.png"
    folder = os.path.join(current_app.root_path, "static", "uploads", UPLOAD_PRECAD)
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, filename)
    with open(filepath, "wb") as f:
        f.write(img_data)
    return filename


from utils.academias_usuario import academias_ids as _get_academias_ids  # noqa: E402  (regra única)


def _get_academia_filtro():
    """Retorna (academia_id, academias)."""
    ids = _get_academias_ids()
    if not ids:
        return None, []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, nome FROM academias WHERE id IN (%s) ORDER BY nome" % ",".join(["%s"] * len(ids)), tuple(ids))
    academias = cur.fetchall()
    cur.close()
    conn.close()
    if len(ids) == 1:
        return ids[0], academias
    raw = request.args.get("academia_id", type=str)
    if raw is not None:
        try:
            aid = int(raw) if raw and raw != "0" else None
        except ValueError:
            aid = None
        # Segurança: só grava na sessão academia que o usuário pode ver — antes
        # gravava o valor da URL e o resto do sistema confiava nele.
        if aid is not None and aid in ids:
            session["academia_gerenciamento_id"] = aid
            session["finance_academia_id"] = aid
    else:
        aid = session.get("academia_gerenciamento_id")
    if aid and aid in ids:
        return aid, academias
    return ids[0], academias


@bp_precadastro.route("/")
@login_required
def lista():
    """Lista pré-cadastros da academia selecionada."""
    academia_id, academias = _get_academia_filtro()
    if not academia_id:
        flash("Selecione uma academia.", "warning")
        return redirect(url_for("academia.painel_academia"))

    busca = request.args.get("busca", "").strip()
    origem_filtro = (request.args.get("origem") or "").strip().lower()
    if origem_filtro not in ("precadastro", "aula_experimental", "matricula"):
        origem_filtro = ""
    modalidade_filtro = request.args.get("modalidade", type=int)
    page = int(request.args.get("page", 1))
    por_pagina = 15
    offset = (page - 1) * por_pagina

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)

    # A origem é derivada quando a coluna está vazia — o mesmo CASE do SELECT,
    # para o filtro e os indicadores enxergarem exatamente o que a lista mostra.
    origem_sql = """COALESCE(origem,
                   CASE
                     WHEN matricula_status IS NOT NULL OR matricula_payment_id IS NOT NULL OR matricula_valor IS NOT NULL THEN 'matricula'
                     WHEN aula_experimental = 1 THEN 'aula_experimental'
                     ELSE 'precadastro'
                   END)"""

    where = "academia_id = %s"
    params = [academia_id]
    if busca:
        where += " AND (nome LIKE %s OR email LIKE %s OR telefone LIKE %s OR cpf LIKE %s)"
        params.extend([f"%{busca}%", f"%{busca}%", f"%{busca}%", f"%{busca}%"])
    if origem_filtro:
        where += f" AND {origem_sql} = %s"
        params.append(origem_filtro)
    if modalidade_filtro:
        # modalidades_ids é "1,7": FIND_IN_SET acha o id na lista.
        where += " AND FIND_IN_SET(%s, REPLACE(COALESCE(modalidades_ids,''), ' ', ''))"
        params.append(str(modalidade_filtro))

    cur.execute(f"SELECT COUNT(*) AS total FROM pre_cadastro WHERE {where}", params)
    total = cur.fetchone()["total"]

    cur.execute(f"""
        SELECT id, nome, email, telefone, data_nascimento, sexo, foto, created_at, aula_experimental,
               COALESCE(origem,
                   CASE
                     WHEN matricula_status IS NOT NULL OR matricula_payment_id IS NOT NULL OR matricula_valor IS NOT NULL THEN 'matricula'
                     WHEN aula_experimental = 1 THEN 'aula_experimental'
                     ELSE 'precadastro'
                   END) AS origem,
               matricula_status, modalidades_ids, TurmaID, matricula_valor,
               (matricula_link IS NOT NULL OR matricula_qrcode IS NOT NULL) AS tem_pagamento
        FROM pre_cadastro
        WHERE {where}
        ORDER BY created_at DESC
        LIMIT %s OFFSET %s
    """, params + [por_pagina, offset])
    precadastros = cur.fetchall()

    # Nome das modalidades e da turma de cada interessado.
    cur.execute(
        """SELECT m.id, m.nome, m.cor FROM modalidade m
           JOIN academia_modalidades am ON am.modalidade_id = m.id
           WHERE am.academia_id = %s ORDER BY m.nome""", (academia_id,))
    modalidades_academia = cur.fetchall()
    _mod_nome = {m["id"]: m for m in modalidades_academia}
    _turmas_ids = {p["TurmaID"] for p in precadastros if p.get("TurmaID")}
    _turma_nome = {}
    if _turmas_ids:
        cur.execute("SELECT TurmaID, Nome FROM turmas WHERE TurmaID IN (%s)"
                    % ",".join(["%s"] * len(_turmas_ids)), tuple(_turmas_ids))
        _turma_nome = {r["TurmaID"]: r["Nome"] for r in cur.fetchall()}
    for p in precadastros:
        ids = [int(x) for x in str(p.get("modalidades_ids") or "").split(",") if x.strip().isdigit()]
        p["modalidades"] = [_mod_nome[i] for i in ids if i in _mod_nome]
        p["turma_nome"] = _turma_nome.get(p.get("TurmaID"))

    # Indicadores do topo: contam a academia inteira, não a página nem o filtro.
    stats = {"precadastro": 0, "aula_experimental": 0, "matricula": 0, "promovidos": 0,
             "matriculas_pagas": 0}
    try:
        cur.execute(
            f"SELECT {origem_sql} AS origem, COUNT(*) AS c FROM pre_cadastro "
            "WHERE academia_id = %s GROUP BY origem",
            (academia_id,),
        )
        for r in cur.fetchall():
            if r["origem"] in stats:
                stats[r["origem"]] = r["c"] or 0
    except Exception:
        pass
    try:
        # Quantos já pagaram a matrícula — o indicador que a secretaria usa
        # para saber quem pode ser promovido a aluno.
        cur.execute(
            "SELECT COUNT(*) AS c FROM pre_cadastro "
            "WHERE academia_id = %s AND matricula_status = 'pago'",
            (academia_id,),
        )
        stats["matriculas_pagas"] = (cur.fetchone() or {}).get("c", 0) or 0
    except Exception:
        stats["matriculas_pagas"] = 0

    try:
        # Promovido = já existe aluno com o mesmo e-mail ou CPF na academia.
        cur.execute("""
            SELECT COUNT(*) AS c FROM pre_cadastro p
            WHERE p.academia_id = %s AND EXISTS (
                SELECT 1 FROM alunos a WHERE a.id_academia = p.academia_id AND (
                    (p.email IS NOT NULL AND p.email <> '' AND a.email = p.email)
                    OR (p.cpf IS NOT NULL AND p.cpf <> ''
                        AND REGEXP_REPLACE(a.cpf, '[^0-9]', '') = REGEXP_REPLACE(p.cpf, '[^0-9]', ''))
                )
            )
        """, (academia_id,))
        stats["promovidos"] = cur.fetchone().get("c", 0) or 0
    except Exception:
        stats["promovidos"] = 0

    cur.execute("SELECT id, nome, slug, valor_matricula FROM academias WHERE id = %s", (academia_id,))
    row = cur.fetchone()
    academia_nome = row.get("nome", "") if row else ""
    academia_slug = row.get("slug") if row else ""
    valor_matricula = row.get("valor_matricula") if row else None
    if not academia_slug and academia_nome:
        academia_slug = _slugify(academia_nome)
        base_slug = academia_slug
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

    total_paginas = ceil(total / por_pagina) if total > 0 else 1

    link_publico = url_for("precadastro.form_publico", academia_slug=academia_slug or academia_id, _external=True)
    link_aula_experimental = url_for("precadastro.aula_experimental_publica", academia_slug=academia_slug or academia_id, _external=True)
    link_matricula = url_for("precadastro.matricula_publica", academia_slug=academia_slug or academia_id, _external=True)

    # Sem gateway configurado a matrícula vira pagamento avulso — a tela precisa
    # dizer qual dos dois caminhos o aluno vai encontrar.
    gateway_ativo = ""
    try:
        from blueprints.financeiro.routes import _gateway_config_academia, _gateway_ativo
        gateway_ativo = _gateway_ativo(_gateway_config_academia(academia_id)) or ""
    except Exception:
        gateway_ativo = ""

    return render_template(
        "precadastro/lista.html",
        precadastros=precadastros,
        gateway_ativo=gateway_ativo,
        busca=busca,
        origem_filtro=origem_filtro,
        modalidade_filtro=modalidade_filtro,
        modalidades_academia=modalidades_academia,
        stats=stats,
        total=total,
        filtrado=bool(busca or origem_filtro or modalidade_filtro),
        pagina_atual=page,
        total_paginas=total_paginas,
        academias=academias,
        academia_id=academia_id,
        academia_nome=academia_nome,
        link_publico=link_publico,
        link_aula_experimental=link_aula_experimental,
        link_matricula=link_matricula,
        valor_matricula=valor_matricula,
    )


# Textos das mensagens que levam cada link público. Ficam aqui, e não em
# whatsapp_templates, porque não são disparo automático: quem envia é a
# secretaria, um número por vez, da própria tela de pré-cadastro.
_LINKS_PUBLICOS = {
    "precadastro": (
        "precadastro.form_publico",
        "Pré-cadastro",
        "Olá! 👋 Faça seu pré-cadastro na *{academia}* pelo link abaixo:\n{link}",
    ),
    "aula_experimental": (
        "precadastro.aula_experimental_publica",
        "Aula experimental",
        "Olá! 👋 Agende sua aula experimental na *{academia}* pelo link abaixo:\n{link}",
    ),
    "matricula": (
        "precadastro.matricula_publica",
        "Matrícula",
        "Olá! 👋 Faça sua matrícula na *{academia}* pelo link abaixo:\n{link}",
    ),
}


def _tel_digitos(valor):
    return re.sub(r"\D", "", valor or "")


@bp_precadastro.route("/enviar-link", methods=["POST"])
@login_required
def enviar_link_whatsapp():
    """Envia um dos links públicos por WhatsApp para o número informado.

    O link é remontado aqui a partir da academia e do tipo — o que vem do
    navegador é só o telefone. Se o microserviço estiver fora ou a academia
    não estiver pareada, devolve `wa` (link wa.me) para a tela oferecer o
    envio manual em vez de só dizer que falhou.
    """
    academia_id, _ = _get_academia_filtro()
    if not academia_id:
        return jsonify({"ok": False, "erro": "Selecione uma academia."}), 400

    tipo = (request.form.get("tipo") or "").strip()
    if tipo not in _LINKS_PUBLICOS:
        return jsonify({"ok": False, "erro": "Link desconhecido."}), 400

    telefone = _tel_digitos(request.form.get("telefone"))
    # 10 dígitos = fixo com DDD; 13 = com o 55 na frente. Fora dessa faixa é
    # engano de digitação, e mandar assim vira mensagem para um número alheio.
    if not (10 <= len(telefone) <= 13):
        return jsonify({"ok": False, "erro": "Número inválido. Use DDD + número."}), 400

    ac = _resolver_academia_por_slug(str(academia_id)) or {}
    endpoint, rotulo, modelo = _LINKS_PUBLICOS[tipo]
    # Link de uma modalidade só: o formulário abre com ela escolhida e travada.
    _kw = {}
    mod = request.form.get("modalidade", type=int)
    if mod:
        _c = get_db_connection(); _k = _c.cursor()
        try:
            _k.execute("SELECT 1 FROM academia_modalidades WHERE academia_id = %s AND modalidade_id = %s",
                       (academia_id, mod))
            if _k.fetchone():
                _kw["modalidade"] = mod
        finally:
            _k.close(); _c.close()
    link = url_for(endpoint, academia_slug=ac.get("slug") or academia_id, _external=True, **_kw)
    mensagem = modelo.format(academia=ac.get("nome") or "nossa academia", link=link)

    from utils import whatsapp as wpp
    from utils import whatsapp_log as wlog

    ok, info = wpp.enviar(academia_id, telefone, mensagem)
    wlog.registrar(academia_id, "link_publico", "entregue" if ok else "falha",
                   telefone=telefone,
                   erro=(info or {}).get("erro") if isinstance(info, dict) else None)

    resposta = {"ok": ok, "rotulo": rotulo}
    if not ok:
        resposta["erro"] = ((info or {}).get("erro") if isinstance(info, dict) else None) \
            or "Não foi possível enviar. O WhatsApp da academia está conectado?"
        tel_wa = telefone if telefone.startswith("55") else "55" + telefone
        resposta["wa"] = "https://wa.me/%s?text=%s" % (tel_wa, quote(mensagem))
    return jsonify(resposta), 200 if ok else 502


# =====================================================================
# 🎟️  CUPONS DE DESCONTO DE MATRÍCULA
# =====================================================================
def _aplicar_cupom(cur, academia_id, codigo, valor_base):
    """Valida o cupom e calcula o desconto sobre `valor_base`.
    Retorna (cupom|None, desconto, valor_final, mensagem). cur é um cursor dict."""
    codigo = (codigo or "").strip().upper()
    valor_base = float(valor_base or 0)
    if not codigo:
        return None, 0.0, valor_base, ""
    cur.execute(
        "SELECT * FROM cupons_matricula WHERE id_academia=%s AND UPPER(codigo)=%s LIMIT 1",
        (academia_id, codigo),
    )
    c = cur.fetchone()
    if not c or not c.get("ativo"):
        return None, 0.0, valor_base, "Cupom inválido."
    hoje = date.today()
    vi, vf = c.get("validade_inicio"), c.get("validade_fim")
    if vi and hoje < vi:
        return None, 0.0, valor_base, "Cupom ainda não está válido."
    if vf and hoje > vf:
        return None, 0.0, valor_base, "Cupom expirado."
    if (c.get("uso") or "todos") == "unico" and (c.get("usos") or 0) >= 1:
        return None, 0.0, valor_base, "Cupom já utilizado."
    if (c.get("tipo") or "percentual") == "percentual":
        desc = round(valor_base * float(c.get("valor") or 0) / 100.0, 2)
    else:
        desc = round(float(c.get("valor") or 0), 2)
    desc = min(max(desc, 0.0), valor_base)
    return c, desc, round(valor_base - desc, 2), ""


def _resolver_academia_por_slug(academia_slug):
    """Retorna (id, nome, slug) da academia pelo slug (ou id). Gera slug se faltar."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, nome, slug, valor_matricula FROM academias WHERE slug = %s", (academia_slug,))
    ac = cur.fetchone()
    if not ac and str(academia_slug).isdigit():
        cur.execute("SELECT id, nome, slug, valor_matricula FROM academias WHERE id = %s", (int(academia_slug),))
        ac = cur.fetchone()
    if ac and not ac.get("slug"):
        base = _slugify(ac.get("nome") or "academia") or "academia"
        slug = base
        n = 1
        while True:
            cur.execute("SELECT id FROM academias WHERE slug = %s AND id != %s", (slug, ac["id"]))
            if cur.fetchone() is None:
                break
            slug = f"{base}-{n}"; n += 1
        cur.execute("UPDATE academias SET slug = %s WHERE id = %s", (slug, ac["id"]))
        conn.commit()
        ac["slug"] = slug
    cur.close()
    conn.close()
    return ac


@bp_precadastro.route("/aula-experimental/<int:aula_id>/pos-aula", methods=["POST"])
@login_required
def enviar_pos_aula(aula_id):
    """Botão "Pedir feedback": manda o pós-aula de uma aula experimental agora.

    A rotina de hora em hora já faz isso sozinha no dia seguinte; o botão
    serve para mandar antes ou reenviar.
    """
    destino = _referrer_seguro(None) or url_for("precadastro.lista")
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""SELECT v.id_academia FROM aulas_experimentais ae
                       JOIN visitantes v ON v.id = ae.visitante_id WHERE ae.id = %s""", (aula_id,))
        r = cur.fetchone()
    finally:
        cur.close(); conn.close()
    if not r or r["id_academia"] not in (_get_academias_ids() or []):
        flash("Aula experimental não encontrada.", "danger")
        return redirect(destino)
    from utils import whatsapp_lembretes as lem
    ok, msg = lem.enviar_pos_aula(aula_id, r["id_academia"], forcar=bool(request.form.get("forcar")))
    flash(("Feedback pedido: " if ok else "") + msg, "success" if ok else "warning")
    return redirect(destino)


@bp_precadastro.route("/editar/<int:precadastro_id>", methods=["GET", "POST"])
@login_required
def editar(precadastro_id):
    """Edita um pré-cadastro existente."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM pre_cadastro WHERE id = %s", (precadastro_id,))
    pc = cur.fetchone()
    if not pc:
        cur.close()
        conn.close()
        flash("Pré-cadastro não encontrado.", "danger")
        return redirect(url_for("precadastro.lista"))

    academia_id = pc["academia_id"]
    ids = _get_academias_ids()
    if academia_id not in ids:
        cur.close()
        conn.close()
        flash("Sem permissão para editar este pré-cadastro.", "danger")
        return redirect(url_for("precadastro.lista"))

    cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
    ac = cur.fetchone()
    academia_nome = ac.get("nome", "") if ac else ""

    if request.method == "POST":
        form = request.form
        nome = (form.get("nome") or "").strip()
        if not nome:
            flash("Nome é obrigatório.", "danger")
            form_data = dict(form)
            form_data.update(pc)
            cur.close()
            conn.close()
            return render_template(
                "precadastro/editar.html",
                p=pc,
                academia_id=academia_id,
                academia_nome=academia_nome,
                form=form_data,
            )
        email = (form.get("email") or "").strip() or None
        telefone = (form.get("telefone") or "").strip() or None
        data_nascimento = form.get("data_nascimento") or None
        sexo = (form.get("sexo") or "").strip() or None
        cpf = (form.get("cpf") or "").strip() or None
        observacoes = (form.get("observacoes") or "").strip() or None
        acesso_sistema = (form.get("acesso_sistema") or "aluno").strip()
        responsavel_eh_proprio = 1 if form.get("responsavel_eh_proprio") == "1" else 0
        email_acesso = (form.get("email_acesso") or "").strip() or None
        resp_nome = (form.get("responsavel_financeiro_nome") or "").strip() or None
        resp_cpf = (form.get("responsavel_financeiro_cpf") or "").strip() or None
        if responsavel_eh_proprio:
            resp_nome = nome
            resp_cpf = cpf

        # Validação: pelo menos um CPF (do aluno OU do responsável financeiro) é obrigatório
        from blueprints.auth.routes import _so_digitos, _valida_cpf
        cpf_aluno_digits = _so_digitos(cpf or "")
        cpf_resp_digits = _so_digitos(resp_cpf or "")

        def _render_editar_erro(msg):
            flash(msg, "danger")
            form_data = dict(form)
            form_data.update(pc)
            cur.close()
            conn.close()
            return render_template(
                "precadastro/editar.html",
                p=pc, academia_id=academia_id, academia_nome=academia_nome,
                form=form_data,
            )

        if not cpf_aluno_digits and not cpf_resp_digits:
            return _render_editar_erro(
                "Informe o CPF do aluno OU o CPF do responsável financeiro. "
                "É necessário ao menos um deles para gerar o login do sistema."
            )
        if cpf_aluno_digits and not _valida_cpf(cpf_aluno_digits):
            return _render_editar_erro("CPF do aluno inválido. Verifique e tente novamente.")
        if cpf_resp_digits and not _valida_cpf(cpf_resp_digits):
            return _render_editar_erro("CPF do responsável financeiro inválido. Verifique e tente novamente.")

        foto_filename = pc.get("foto")
        foto_dataurl = (form.get("foto") or "").strip()
        foto_file = request.files.get("foto_arquivo")
        if foto_dataurl.startswith("data:"):
            foto_filename = _salvar_foto_precad_base64(foto_dataurl, "precad")
        elif foto_file and foto_file.filename:
            foto_filename = _salvar_foto_precad_file(foto_file, "precad")

        if not foto_filename:
            flash("A foto do aluno é obrigatória. Use a câmera ou envie uma imagem.", "danger")
            form_data = dict(form)
            form_data.update(pc)
            cur.close()
            conn.close()
            return render_template(
                "precadastro/editar.html",
                p=pc,
                academia_id=academia_id,
                academia_nome=academia_nome,
                form=form_data,
            )

        try:
            cur.execute("SHOW COLUMNS FROM pre_cadastro LIKE 'acesso_sistema'")
            tem_acesso = cur.fetchone() is not None
        except Exception:
            tem_acesso = False

        try:
            if tem_acesso:
                cur.execute(
                    """
                    UPDATE pre_cadastro SET
                        nome=%s, email=%s, telefone=%s, data_nascimento=%s, sexo=%s, cpf=%s,
                        observacoes=%s, foto=%s, responsavel_financeiro_nome=%s, responsavel_financeiro_cpf=%s,
                        acesso_sistema=%s, responsavel_eh_proprio=%s, email_acesso=%s
                    WHERE id=%s
                    """,
                    (
                        nome, email, telefone, data_nascimento, sexo, cpf,
                        observacoes, foto_filename, resp_nome, resp_cpf,
                        acesso_sistema, responsavel_eh_proprio, email_acesso,
                        precadastro_id,
                    ),
                )
            else:
                cur.execute(
                    """
                    UPDATE pre_cadastro SET
                        nome=%s, email=%s, telefone=%s, data_nascimento=%s, sexo=%s, cpf=%s,
                        observacoes=%s, foto=%s, responsavel_financeiro_nome=%s, responsavel_financeiro_cpf=%s
                    WHERE id=%s
                    """,
                    (
                        nome, email, telefone, data_nascimento, sexo, cpf,
                        observacoes, foto_filename, resp_nome, resp_cpf,
                        precadastro_id,
                    ),
                )
            # Modalidade e turma: a secretaria pode corrigir o que o interessado
            # escolheu (ou preencher quem veio antes de o formulário perguntar).
            if request.form.get("pc_modalidade_presente"):
                from utils import turma_plano
                _k = conn.cursor(dictionary=True)
                try:
                    _op = turma_plano.opcoes(_k, academia_id)
                    _mods, _turma, _erro = turma_plano.ler_escolha(request.form, _op)
                    if _turma is None and (request.form.get("turma_id") or "").strip():
                        flash(_erro or "Turma inválida — mantida a anterior.", "warning")
                    else:
                        _k.execute("UPDATE pre_cadastro SET modalidades_ids = %s, TurmaID = %s WHERE id = %s",
                                   (",".join(str(m) for m in _mods) or None,
                                    _turma["id"] if _turma else None, precadastro_id))
                finally:
                    _k.close()
            conn.commit()
            cur.close()
            conn.close()
            flash("Pré-cadastro atualizado com sucesso.", "success")
            return redirect(url_for("precadastro.lista", academia_id=academia_id))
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
                    "Execute: .venv/bin/python migrations/executar_drop_unique_responsavel_financeiro_cpf.py",
                    "danger",
                )
            else:
                flash(f"Erro ao atualizar: {e}", "danger")
            return render_template(
                "precadastro/editar.html",
                p=pc,
                academia_id=academia_id,
                academia_nome=academia_nome,
                form=dict(request.form),
            )

    cur.close()
    conn.close()
    form = {}
    for k, v in pc.items():
        if v is None:
            form[k] = ""
        elif hasattr(v, "strftime"):
            form[k] = v.strftime("%Y-%m-%d") if v else ""
        else:
            form[k] = str(v)
    form["responsavel_eh_proprio"] = "1" if pc.get("responsavel_eh_proprio") else ""
    form["acesso_sistema"] = pc.get("acesso_sistema") or "aluno"
    form["email_acesso"] = pc.get("email_acesso") or pc.get("email") or ""
    return render_template(
        "precadastro/editar.html",
        p=pc,
        academia_id=academia_id,
        academia_nome=academia_nome,
        form=form,
    )


@bp_precadastro.app_template_global("opcoes_modalidade_turma")
def opcoes_modalidade_turma(academia_id):
    """Modalidades, turmas e faixas da academia para a tela de edição do pré-cadastro."""
    from utils import turma_plano
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        return turma_plano.opcoes(cur, academia_id)
    except Exception:
        return {"modalidades": [], "turmas": [], "graduacoes": []}
    finally:
        cur.close()
        conn.close()


@bp_precadastro.route("/<int:precadastro_id>/excluir", methods=["POST"])
@login_required
def excluir(precadastro_id):
    """Exclui um pré-cadastro."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, academia_id, nome FROM pre_cadastro WHERE id = %s", (precadastro_id,))
    pc = cur.fetchone()
    if not pc:
        cur.close()
        conn.close()
        flash("Pré-cadastro não encontrado.", "danger")
        return redirect(url_for("precadastro.lista"))

    academia_id = pc["academia_id"]
    ids = _get_academias_ids()
    if academia_id not in ids:
        cur.close()
        conn.close()
        flash("Sem permissão para excluir este pré-cadastro.", "danger")
        return redirect(url_for("precadastro.lista"))

    try:
        cur.execute("DELETE FROM pre_cadastro WHERE id = %s", (precadastro_id,))
        conn.commit()
        cur.close()
        conn.close()
        flash(f'Pré-cadastro de "{pc.get("nome", "")}" excluído com sucesso.', "success")
    except Exception as e:
        conn.rollback()
        cur.close()
        conn.close()
        flash(f"Erro ao excluir: {e}", "danger")
    return redirect(url_for("precadastro.lista", academia_id=academia_id))


def _gerar_senha_aleatoria(tamanho=8):
    """
    Senha temporária legível: sem caracteres que se confundem (0/O, 1/l/I), porque
    ela é lida em e-mail ou WhatsApp e digitada à mão.
    """
    import secrets
    alfabeto = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alfabeto) for _ in range(tamanho))


def _enviar_credenciais(cur, pc, academia_id, login, senha):
    """
    Manda as credenciais ao responsável por e-mail e, se houver telefone, também
    por WhatsApp. Retorna (destino_email, enviou_email, enviou_whatsapp).

    Best-effort: falha de envio não derruba a promoção, que já foi concluída.
    """
    from utils.email_utils import enviar_email_credenciais_acesso
    from utils import whatsapp

    destinatario = (pc.get("responsavel_nome") or pc.get("responsavel_financeiro_nome")
                    or pc.get("nome") or "").strip()
    email = (pc.get("email") or pc.get("email_acesso") or "").strip()
    telefone = (pc.get("tel_celular") or pc.get("telefone") or "").strip()

    cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
    linha = cur.fetchone()
    academia_nome = (linha or {}).get("nome") or "sua academia"
    link_login = url_for("auth.login", _external=True)

    enviou_email = False
    if email:
        enviou_email = enviar_email_credenciais_acesso(
            email, destinatario, pc.get("nome"), academia_nome, login, senha, link_login)

    enviou_whats = False
    digitos = re.sub(r"\D", "", telefone)
    if len(digitos) in (10, 11) and academia_id:
        try:
            if whatsapp.disponivel() and whatsapp.conectado(academia_id):
                mensagem = (
                    f"Olá, {destinatario}! O cadastro de {pc.get('nome')} foi concluído "
                    f"na {academia_nome}.\n\n"
                    f"Acesse: {link_login}\nUsuário: {login}\nSenha: {senha}\n\n"
                    "Troque a senha no primeiro acesso."
                )
                enviou_whats, _ = whatsapp.enviar(academia_id, digitos, mensagem)
        except Exception:
            enviou_whats = False

    return email, enviou_email, enviou_whats


# Nome da coluna -> como o campo se chama na tela, para o erro falar a língua
# de quem está na secretaria e não a do banco.
_CAMPO_NA_TELA = {
    "nome": "Nome", "nome_pai": "Nome do pai", "nome_mae": "Nome da mãe",
    "nome_social": "Nome social", "cpf": "CPF", "rg": "RG", "email": "E-mail",
    "telefone": "Telefone", "cep": "CEP", "rua": "Rua", "numero": "Número",
    "complemento": "Complemento", "bairro": "Bairro", "cidade": "Cidade",
    "estado": "Estado", "responsavel_financeiro_nome": "Nome do responsável financeiro",
    "responsavel_financeiro_cpf": "CPF do responsável financeiro",
    "responsavel_parentesco": "Parentesco do responsável",
}


def _erro_legivel(e):
    """Mensagem de erro da promoção em português, não em MySQL.

    O caso que motivou isto foi "Data too long for column 'numero'": quem
    escreveu "138 Apto 301" no número da casa recebia o erro cru do banco e não
    tinha como saber qual campo encurtar. A largura das colunas foi corrigida
    na migração PC-01, mas texto colado de fora continua podendo estourar
    qualquer limite — então o erro precisa dizer onde mexer.
    """
    texto = str(e)
    achado = re.search(r"Data too long for column '([^']+)'", texto)
    if achado:
        coluna = achado.group(1)
        rotulo = _CAMPO_NA_TELA.get(coluna, coluna)
        return (f"O campo “{rotulo}” está longo demais para o cadastro de aluno. "
                f"Edite o pré-cadastro e encurte esse campo antes de promover.")
    achado = re.search(r"Duplicate entry '([^']*)' for key '([^']+)'", texto)
    if achado:
        valor, chave = achado.group(1), achado.group(2)
        if "cpf" in chave.lower():
            return (f"O CPF {valor} já está cadastrado em outro registro. "
                    "Confira se esta pessoa já foi promovida antes.")
        return (f"Já existe um cadastro com este valor ({valor}). "
                "Confira se esta pessoa já foi promovida antes.")
    return f"Erro ao promover: {e}"


@bp_precadastro.route("/<int:precadastro_id>/promover", methods=["GET", "POST"])
@login_required
def promover(precadastro_id):
    """Promove pré-cadastro para usuário com múltiplos perfis. GET mostra formulário, POST processa."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM pre_cadastro WHERE id = %s", (precadastro_id,))
    pc = cur.fetchone()
    if not pc:
        cur.close()
        conn.close()
        flash("Pré-cadastro não encontrado.", "danger")
        return redirect(url_for("precadastro.lista"))

    academia_id = pc["academia_id"]
    ids = _get_academias_ids()
    if academia_id not in ids:
        cur.close()
        conn.close()
        flash("Sem permissão para promover pré-cadastros desta academia.", "danger")
        return redirect(url_for("precadastro.lista"))

    cur.execute(
        """
        SELECT ac.id_associacao, ass.id_federacao
        FROM academias ac
        LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
        WHERE ac.id = %s
        """,
        (academia_id,),
    )
    row = cur.fetchone()
    id_associacao = row.get("id_associacao") if row else None
    id_federacao = row.get("id_federacao") if row else None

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
    roles_disponiveis = cur.fetchall()

    # Buscar alunos para vínculo (aluno e responsavel)
    cur.execute(
        """SELECT id, nome, usuario_id FROM alunos WHERE id_academia = %s AND ativo = 1 AND status = 'ativo'
           ORDER BY nome""",
        (academia_id,),
    )
    todos_alunos = cur.fetchall()
    alunos_para_aluno = [a for a in todos_alunos if not a.get("usuario_id")]
    alunos_para_responsavel = todos_alunos

    if request.method == "GET":
        cur.close()
        conn.close()
        return render_template(
            "precadastro/promover.html",
            precadastro=pc,
            academia_id=academia_id,
            roles_disponiveis=roles_disponiveis,
            alunos_para_aluno=alunos_para_aluno,
            alunos_para_responsavel=alunos_para_responsavel,
        )

    # POST: Processar promoção
    roles_escolhidas = request.form.getlist("roles")
    email_usuario = (request.form.get("email_usuario") or "").strip()
    senha_usuario = (request.form.get("senha_usuario") or "").strip()
    senha_gerada = False
    tem_role_aluno = any(
        r.get("chave") == "aluno" and str(r.get("id")) in roles_escolhidas
        for r in roles_disponiveis
    )
    tem_role_responsavel = any(
        r.get("chave") == "responsavel" and str(r.get("id")) in roles_escolhidas
        for r in roles_disponiveis
    )
    aluno_ids_responsavel = [int(x) for x in request.form.getlist("aluno_ids") if str(x).strip().isdigit()]

    if not roles_escolhidas:
        cur.close()
        conn.close()
        flash("Selecione ao menos um perfil para promover.", "danger")
        return redirect(url_for("precadastro.promover", precadastro_id=precadastro_id))

    # Se precisa criar usuário, validar email e senha
    precisa_usuario = any(
        r.get("chave") in ["professor", "gestor_academia", "gestor_associacao", "responsavel", "visitante"]
        and str(r.get("id")) in roles_escolhidas
        for r in roles_disponiveis
    )
    
    # Verificar se usuário quer criar usuário mesmo quando seleciona apenas aluno
    criar_usuario_check = request.form.get("criar_usuario") == "1"
    tem_role_aluno_apenas = (
        any(r.get("chave") == "aluno" and str(r.get("id")) in roles_escolhidas for r in roles_disponiveis)
        and not precisa_usuario
    )
    
    # Se apenas aluno e checkbox marcado, também precisa criar usuário
    if tem_role_aluno_apenas and criar_usuario_check:
        precisa_usuario = True
    
    if precisa_usuario:
        if not email_usuario:
            email_usuario = pc.get("email") or pc.get("email_acesso")
        if not email_usuario:
            cur.close()
            conn.close()
            flash("E-mail é obrigatório para criar usuário. Informe um e-mail válido.", "danger")
            return redirect(url_for("precadastro.promover", precadastro_id=precadastro_id))
        # Sem senha digitada, o sistema gera uma e envia ao responsável. Assim
        # ninguém precisa inventar senha nem combiná-la por fora.
        if not senha_usuario:
            senha_usuario = _gerar_senha_aleatoria()
            senha_gerada = True

    try:
        usuario_id = None
        aluno_id = None
        origem_cpf = None  # 'aluno' | 'responsavel_financeiro' | None
        usuario_reaproveitado = None  # nome do usuário já existente reusado, se houve

        # Criar usuário se necessário
        if precisa_usuario:
            # E-mail pode repetir entre usuários (login agora é por CPF, não e-mail).

            # CPF para login:
            #   - Se a role inclui "aluno": prioriza CPF do aluno; fallback para responsável financeiro.
            #   - Se for só "responsável" (sem aluno): prioriza CPF do responsável financeiro;
            #     fallback para CPF do aluno (caso esteja preenchido como CPF do responsável).
            from blueprints.auth.routes import _so_digitos as _cpf_digits, _valida_cpf as _cpf_ok
            cpf_aluno_d = _cpf_digits(pc.get("cpf") or "")
            cpf_resp_d = _cpf_digits(pc.get("responsavel_financeiro_cpf") or "")
            cpf_login = None
            origem_cpf = None
            if tem_role_responsavel and not tem_role_aluno:
                # Usuário responsável: usa CPF do responsável financeiro
                if cpf_resp_d and _cpf_ok(cpf_resp_d):
                    cpf_login = cpf_resp_d
                    origem_cpf = "responsavel_financeiro"
                elif cpf_aluno_d and _cpf_ok(cpf_aluno_d):
                    cpf_login = cpf_aluno_d
                    origem_cpf = "aluno"
            else:
                # Demais casos: prioriza CPF do aluno
                if cpf_aluno_d and _cpf_ok(cpf_aluno_d):
                    cpf_login = cpf_aluno_d
                    origem_cpf = "aluno"
                elif cpf_resp_d and _cpf_ok(cpf_resp_d):
                    cpf_login = cpf_resp_d
                    origem_cpf = "responsavel_financeiro"

            if not cpf_login:
                cur.close()
                conn.close()
                flash(
                    "Pré-cadastro sem CPF válido (nem do aluno, nem do responsável financeiro). "
                    "Edite o pré-cadastro e informe um CPF antes de promover.",
                    "danger",
                )
                return redirect(url_for("precadastro.promover", precadastro_id=precadastro_id))

            # CPF já cadastrado é o caso da mãe que já tem outro filho na
            # academia. Antes a promoção parava aqui e o aluno nem era criado —
            # a secretaria tinha que refazer tudo na mão. Quando a promoção é só
            # de responsável, reaproveita o usuário e pendura o novo aluno nele.
            # Nos demais perfis o erro continua: virar professor ou gestor em
            # cima de um login alheio é grave demais para acontecer sozinho.
            cur.execute("SELECT id, nome FROM usuarios WHERE cpf = %s LIMIT 1", (cpf_login,))
            usuario_existente = cur.fetchone()
            chaves_escolhidas = {
                r.get("chave") for r in roles_disponiveis
                if str(r.get("id")) in roles_escolhidas
            }
            pode_reaproveitar = bool(usuario_existente) and chaves_escolhidas == {"responsavel"}

            if usuario_existente and not pode_reaproveitar:
                cur.close()
                conn.close()
                flash(
                    "Já existe um usuário com este CPF. Verifique no cadastro se o usuário já foi criado anteriormente.",
                    "danger",
                )
                return redirect(url_for("precadastro.promover", precadastro_id=precadastro_id))

            # Nome do usuário: quem está sendo criado, não de quem ele cuida.
            # Só "responsável" (sem a role aluno) é o responsável financeiro em
            # pessoa — o login sai com o CPF dele, e sair com o nome do filho
            # deixava a lista de usuários cheia de criança que não loga.
            if tem_role_responsavel and not tem_role_aluno:
                nome_usuario = (pc.get("responsavel_financeiro_nome")
                                or pc.get("responsavel_nome")
                                or pc.get("nome"))
            else:
                nome_usuario = pc.get("nome")

            if pode_reaproveitar:
                usuario_id = usuario_existente["id"]
                usuario_reaproveitado = usuario_existente.get("nome") or nome_usuario
                # Conta que já existe fica com a senha dela: nada de sobrescrever
                # nem de mandar credenciais novas para quem já entra no sistema.
                senha_gerada = False
                # Só a role de responsável entra na conta existente, e resolvida
                # pela lista do servidor — nunca por um id que veio no POST.
                for _r in roles_disponiveis:
                    if _r.get("chave") == "responsavel" and str(_r.get("id")) in roles_escolhidas:
                        from utils.acesso_academia import inserir_papel
                        inserir_papel(cur, usuario_id, _r["id"], academia_id)
                cur.execute(
                    "INSERT IGNORE INTO usuarios_academias (usuario_id, academia_id) VALUES (%s, %s)",
                    (usuario_id, academia_id),
                )
            else:
                cur.execute(
                    """INSERT INTO usuarios (nome, email, cpf, senha, id_academia, id_associacao, id_federacao)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (nome_usuario, email_usuario, cpf_login, generate_password_hash(senha_usuario),
                     academia_id, id_associacao, id_federacao),
                )
                usuario_id = cur.lastrowid

                # Vincular roles
                from utils.acesso_academia import inserir_papel
                for rid in roles_escolhidas:
                    inserir_papel(cur, usuario_id, rid, academia_id)   # papel desta academia (MM-14)

                # Vincular academia
                cur.execute("INSERT INTO usuarios_academias (usuario_id, academia_id) VALUES (%s, %s)", (usuario_id, academia_id))

        # Criar/vincular aluno se role aluno está selecionada,
        # OU se for responsável (precisamos do cadastro do aluno mesmo sem login do aluno).
        aluno_criado_via_responsavel = False  # True quando o aluno foi criado só por causa do responsável
        if tem_role_aluno or tem_role_responsavel:
            aluno_id = None

            # Verificar se aluno já está cadastrado (por CPF ou nome+data_nasc)
            cpf_precad = (pc.get("cpf") or "").strip()
            cpf_digits = "".join(filter(str.isdigit, cpf_precad)) if cpf_precad else ""
            nome_precad = (pc.get("nome") or "").strip()
            data_nasc_precad = pc.get("data_nascimento")

            aluno_existente = None
            if cpf_digits and len(cpf_digits) >= 11:
                cur.execute(
                    """
                    SELECT id, nome, data_nascimento FROM alunos
                    WHERE REPLACE(REPLACE(REPLACE(COALESCE(cpf,''), '.', ''), '-', ''), ' ', '') = %s
                    """,
                    (cpf_digits,),
                )
                aluno_existente = cur.fetchone()
            elif nome_precad:
                cur.execute(
                    """
                    SELECT id, nome FROM alunos
                    WHERE TRIM(nome) = %s AND (data_nascimento = %s OR (%s IS NULL AND data_nascimento IS NULL))
                    """,
                    (nome_precad, data_nasc_precad, data_nasc_precad),
                )
                aluno_existente = cur.fetchone()

            if aluno_existente:
                # Aluno já existe - vincular usuário ao aluno existente apenas se for "aluno"
                # (responsável NÃO sobrescreve o usuario_id do aluno).
                aluno_id = aluno_existente["id"]
                if usuario_id and tem_role_aluno:
                    cur.execute(
                        "UPDATE alunos SET usuario_id = %s WHERE id = %s AND (usuario_id IS NULL OR usuario_id = %s)",
                        (usuario_id, aluno_id, usuario_id),
                    )
                # O telefone do pré-cadastro também serve a quem já estava na
                # base sem número: só preenche o que está vazio, nunca sobrescreve.
                _tel_pc = (pc.get("telefone") or pc.get("tel_celular") or "").strip()
                if _tel_pc:
                    cur.execute(
                        """UPDATE alunos
                              SET telefone = COALESCE(NULLIF(TRIM(telefone), ''), %s),
                                  tel_celular = COALESCE(NULLIF(TRIM(tel_celular), ''), %s),
                                  responsavel_financeiro_telefone =
                                      COALESCE(NULLIF(TRIM(responsavel_financeiro_telefone), ''), %s)
                            WHERE id = %s""",
                        (_tel_pc, _tel_pc, _tel_pc, aluno_id),
                    )
                # Uma pessoa, várias matrículas: quem já tem cadastro (outra academia
                # ou outra modalidade) é matriculado aqui, sem duplicar a pessoa.
                # O pré-cadastro é público: só liga se nome e nascimento conferem
                # com o CPF — senão alguém poderia puxar dados alheios pelo CPF.
                from utils.alunos_academias import (aluno_vinculado_a_academia,
                                                    matricular_pessoa_existente, mesma_pessoa)
                _ja_aqui = aluno_vinculado_a_academia(cur, aluno_id, academia_id)
                _confere = ("data_nascimento" not in aluno_existente
                            or mesma_pessoa(aluno_existente, pc.get("nome"), pc.get("data_nascimento")))
                if not _confere:
                    flash("Este CPF já tem cadastro com outro nome ou data de nascimento. O pré-cadastro "
                          "foi aprovado, mas o aluno NÃO foi matriculado nesta academia: confira os "
                          "dados com ele antes de matricular.", "warning")
                else:
                    _mods = [int(x) for x in str(pc.get("modalidades_ids") or "")
                             .replace(";", ",").split(",") if x.strip().isdigit()]
                    _turma = pc.get("TurmaID")
                    _grad = pc.get("graduacao_id")
                    _faixas = {}
                    if _grad and str(_grad).isdigit():
                        cur.execute("SELECT modalidade_id FROM graduacao WHERE id = %s", (int(_grad),))
                        _gm = (cur.fetchone() or {}).get("modalidade_id")
                        if _gm:
                            _faixas = {int(_gm): int(_grad)}
                    _ok_m, _msg_m = matricular_pessoa_existente(
                        cur, aluno_id, academia_id, modalidades_ids=_mods,
                        turma_ids=[_turma] if _turma and str(_turma).isdigit() else [],
                        faixas=_faixas, usuario_id=getattr(current_user, "id", None))
                    if _ok_m and not _ja_aqui:
                        flash(f'{aluno_existente["nome"]} já tinha cadastro: foi matriculado(a) nesta '
                              "academia, sem duplicar a pessoa.", "info")
            else:
                # Criar novo aluno automaticamente a partir do pré-cadastro
                # Função auxiliar para limpar valores e converter para None
                def _clean_value(val):
                    """Converte valores vazios, 'None', None para NULL."""
                    if val is None:
                        return None
                    if isinstance(val, str):
                        val = val.strip()
                        if val == "" or val.lower() in ("none", "null", "undefined", "nan"):
                            return None
                        # Verificar se é string "None" ou similar
                        if val.lower() == "none":
                            return None
                    elif isinstance(val, (int, float)):
                        # Manter números válidos (exceto NaN)
                        import math
                        if isinstance(val, float) and math.isnan(val):
                            return None
                        return val
                    return val if val else None
                
                graduacao_id = pc.get("graduacao_id")
                if graduacao_id and str(graduacao_id).isdigit():
                    graduacao_id = int(graduacao_id)
                else:
                    graduacao_id = None

                turma_id = pc.get("TurmaID")
                if turma_id and str(turma_id).isdigit():
                    turma_id = int(turma_id)
                else:
                    turma_id = None

                telefone_principal = _clean_value(pc.get("telefone") or pc.get("tel_celular"))
                # O pré-cadastro guarda um telefone só, e ele é obrigatório no
                # formulário público. Sem espalhá-lo aqui o aluno nascia com o
                # número apenas em `telefone`: a ficha pedia "Telefone celular" e
                # "Telefone do responsável financeiro" em branco, e a cobrança e o
                # lembrete de WhatsApp ficavam sem destino. Quem já veio com o
                # campo preenchido (pré-cadastro editado na secretaria) manda.
                tel_celular = _clean_value(pc.get("tel_celular")) or telefone_principal
                tel_resp_financeiro = (
                    _clean_value(pc.get("responsavel_financeiro_telefone")) or telefone_principal
                )
                
                # Limpar peso - converter para float ou None
                peso_val = _clean_value(pc.get("peso"))
                peso = None
                if peso_val:
                    try:
                        peso = float(str(peso_val).replace(",", "."))
                    except (ValueError, TypeError):
                        peso = None

                cur.execute(
                    """
                    INSERT INTO alunos (
                        nome, data_nascimento, sexo, status, ativo, data_matricula,
                        graduacao_id, peso, zempo, telefone, email, observacoes, ultimo_exame_faixa,
                        TurmaID, cpf, id_academia, id_associacao, id_federacao,
                        nome_pai, nome_mae, responsavel_nome, responsavel_parentesco,
                        nacionalidade, rg, orgao_emissor, rg_data_emissao,
                        cep, rua, numero, complemento, bairro, cidade, estado,
                        tel_residencial, tel_comercial, tel_celular, tel_outro,
                        responsavel_financeiro_nome, responsavel_financeiro_cpf,
                        responsavel_financeiro_telefone, foto, usuario_id
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        _clean_value(pc.get("nome")),
                        _clean_value(pc.get("data_nascimento")),
                        _clean_value(pc.get("sexo")),
                        "ativo",
                        1,  # Campo ativo: usar 1 como padrão (coluna não permite NULL)
                        date.today(),
                        graduacao_id,
                        peso,
                        _clean_value(pc.get("zempo")),
                        telefone_principal,
                        _clean_value(pc.get("email")),
                        _clean_value(pc.get("observacoes")),
                        _clean_value(pc.get("ultimo_exame_faixa")),
                        turma_id,
                        _clean_value(pc.get("cpf")),
                        academia_id,
                        id_associacao,
                        id_federacao,
                        _clean_value(pc.get("nome_pai")),
                        _clean_value(pc.get("nome_mae")),
                        _clean_value(pc.get("responsavel_nome")),
                        _clean_value(pc.get("responsavel_parentesco")),
                        _clean_value(pc.get("nacionalidade")),
                        _clean_value(pc.get("rg")),
                        _clean_value(pc.get("orgao_emissor")),
                        _clean_value(pc.get("rg_data_emissao")),
                        _clean_value(pc.get("cep")),
                        _clean_value(pc.get("endereco")),
                        _clean_value(pc.get("numero")),
                        _clean_value(pc.get("complemento")),
                        _clean_value(pc.get("bairro")),
                        _clean_value(pc.get("cidade")),
                        _clean_value(pc.get("estado")),
                        _clean_value(pc.get("tel_residencial")),
                        _clean_value(pc.get("tel_comercial")),
                        tel_celular,
                        _clean_value(pc.get("tel_outro")),
                        _clean_value(pc.get("responsavel_financeiro_nome")),
                        _clean_value(pc.get("responsavel_financeiro_cpf")),
                        tel_resp_financeiro,
                        f"{UPLOAD_PRECAD}/{pc['foto']}" if pc.get("foto") else None,
                        # Só vincula o usuário ao aluno se a role escolhida for "aluno".
                        # Quando é só responsável, o aluno fica sem usuário (aluno não loga).
                        usuario_id if tem_role_aluno else None,
                    ),
                )
                aluno_id = cur.lastrowid
                if not tem_role_aluno and tem_role_responsavel:
                    aluno_criado_via_responsavel = True

                # A matrícula foi paga enquanto isto ainda era um pré-cadastro,
                # e a receita ficou apontando só para "Pré-cadastro #N". O
                # pré-cadastro é apagado no fim desta aprovação: sem carimbar o
                # aluno agora, aquele pagamento perde o dono e a ficha
                # financeira dele volta a depender do nome.
                try:
                    cur.execute(
                        """UPDATE receitas SET id_aluno = %s
                           WHERE id_academia = %s AND categoria = 'Matrículas'
                             AND id_aluno IS NULL
                             AND (observacoes = %s OR observacoes LIKE %s)""",
                        (aluno_id, academia_id, f"Pré-cadastro #{precadastro_id}",
                         f"Pré-cadastro #{precadastro_id} ·%"),
                    )
                except Exception:
                    # Sem a coluna (migração não rodada) a aprovação segue igual.
                    current_app.logger.warning(
                        "Receita da matrícula do pré-cadastro %s não pôde ser "
                        "vinculada ao aluno %s", precadastro_id, aluno_id)

                # As modalidades escolhidas no pré-cadastro morriam aqui: o
                # aluno nascia sem nenhuma e a tela de matrícula (logo adiante)
                # abria em branco. Vêm como texto ("3,5"), daí a limpeza.
                for _mid in {
                    int(x) for x in str(pc.get("modalidades_ids") or "")
                    .replace(";", ",").split(",") if x.strip().isdigit()
                }:
                    cur.execute(
                        "INSERT IGNORE INTO aluno_modalidades (aluno_id, modalidade_id) VALUES (%s, %s)",
                        (aluno_id, _mid),
                    )
                # A faixa escolhida no pré-cadastro vai para a modalidade dela
                # (graduação por modalidade: judô e jiu-jitsu não se misturam).
                if graduacao_id:
                    from utils import graduacao_modalidade as grad_mod
                    grad_mod.registrar(cur, aluno_id, graduacao_id,
                                       _clean_value(pc.get("ultimo_exame_faixa")))
                if turma_id:
                    cur.execute(
                        "INSERT IGNORE INTO aluno_turmas (aluno_id, TurmaID) VALUES (%s, %s)",
                        (aluno_id, turma_id),
                    )
                    # O plano da turma vira o plano padrão do aluno: a tela de
                    # matrícula, logo adiante, já abre com a mensalidade certa.
                    try:
                        cur.execute("SELECT mensalidade_id FROM turmas WHERE TurmaID = %s", (turma_id,))
                        _pl = (cur.fetchone() or {}).get("mensalidade_id")
                        if _pl:
                            cur.execute(
                                "UPDATE alunos SET plano_mensalidade_id = %s "
                                "WHERE id = %s AND plano_mensalidade_id IS NULL", (_pl, aluno_id))
                    except Exception:
                        pass

                # Garantir vínculo correto (aluno só recebe usuario_id se for aluno)
                if usuario_id and tem_role_aluno:
                    cur.execute(
                        "UPDATE alunos SET usuario_id = %s WHERE id = %s",
                        (usuario_id, aluno_id),
                    )

        # Vincular responsável aos alunos:
        #   - aos alunos selecionados manualmente no formulário (aluno_ids_responsavel)
        #   - ao aluno do próprio pré-cadastro, se a role é "responsável" e temos um aluno_id
        if tem_role_responsavel and usuario_id:
            ids_para_vincular = list(aluno_ids_responsavel)
            if aluno_id and aluno_id not in ids_para_vincular:
                ids_para_vincular.append(aluno_id)
            for aid in ids_para_vincular:
                cur.execute(
                    "SELECT 1 FROM alunos WHERE id = %s AND id_academia = %s",
                    (aid, academia_id),
                )
                if cur.fetchone():
                    cur.execute(
                        "INSERT IGNORE INTO responsavel_alunos (usuario_id, aluno_id) VALUES (%s, %s)",
                        (usuario_id, aid),
                    )

        # Criar registro de professor se role professor está selecionada
        tem_role_professor = any(
            r.get("chave") == "professor" and str(r.get("id")) in roles_escolhidas 
            for r in roles_disponiveis
        )
        if tem_role_professor and usuario_id:
            # Verificar se já existe professor com este usuario_id
            cur.execute("SELECT id FROM professores WHERE usuario_id = %s", (usuario_id,))
            if not cur.fetchone():
                telefone_professor = pc.get("telefone") or pc.get("tel_celular") or None
                email_professor = email_usuario or pc.get("email") or None
                cur.execute(
                    """
                    INSERT INTO professores (nome, email, telefone, usuario_id, id_academia, id_associacao, ativo)
                    VALUES (%s, %s, %s, %s, %s, %s, 1)
                    """,
                    (
                        pc.get("nome"),
                        email_professor,
                        telefone_professor,
                        usuario_id,
                        academia_id,
                        id_associacao,
                    ),
                )

        # Criar registro de visitante se role visitante está selecionada
        tem_role_visitante = any(
            r.get("chave") == "visitante" and str(r.get("id")) in roles_escolhidas 
            for r in roles_disponiveis
        )
        if tem_role_visitante and usuario_id:
            # Verificar se já existe visitante com este usuario_id
            cur.execute("SELECT id FROM visitantes WHERE usuario_id = %s", (usuario_id,))
            if not cur.fetchone():
                # Buscar limite de aulas da academia
                cur.execute("SELECT aulas_experimentais_permitidas FROM academias WHERE id = %s", (academia_id,))
                acad_row = cur.fetchone()
                limite_aulas = acad_row.get("aulas_experimentais_permitidas") if acad_row else None
                
                telefone_visitante = pc.get("telefone") or pc.get("tel_celular") or None
                email_visitante = email_usuario or pc.get("email") or None
                foto_visitante = f"{UPLOAD_PRECAD}/{pc['foto']}" if pc.get("foto") else None
                
                cur.execute(
                    """
                    INSERT INTO visitantes (nome, email, telefone, data_nascimento, foto, usuario_id, id_academia, aulas_experimentais_permitidas, ativo)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1)
                    """,
                    (
                        pc.get("nome"),
                        email_visitante,
                        telefone_visitante,
                        pc.get("data_nascimento"),
                        foto_visitante,
                        usuario_id,
                        academia_id,
                        limite_aulas,
                    ),
                )

        # Credenciais para o responsável — antes de fechar o cursor, e depois do
        # commit: se o envio falhar, a promoção já está gravada.
        aviso_credenciais = None
        if usuario_id and senha_gerada:
            try:
                destino, por_email, por_whats = _enviar_credenciais(
                    cur, pc, academia_id, cpf_login, senha_usuario)
                canais = []
                if por_email:
                    canais.append(f"e-mail ({destino})")
                if por_whats:
                    canais.append("WhatsApp")
                if canais:
                    aviso_credenciais = ("Dados de acesso enviados por "
                                         + " e ".join(canais) + ".", "success")
                else:
                    # Sem envio, a senha precisa aparecer na tela para não se perder.
                    aviso_credenciais = (
                        f"Não foi possível enviar as credenciais. Anote e repasse ao "
                        f"responsável — usuário: {cpf_login} / senha: {senha_usuario}",
                        "warning")
            except Exception:
                current_app.logger.exception("Falha ao enviar credenciais de acesso")
                aviso_credenciais = (
                    f"Usuário criado, mas o envio das credenciais falhou. "
                    f"Usuário: {cpf_login} / senha: {senha_usuario}", "warning")

        # Remover pré-cadastro
        cur.execute("DELETE FROM pre_cadastro WHERE id = %s", (precadastro_id,))
        conn.commit()
        cur.close()
        conn.close()

        if aviso_credenciais:
            flash(aviso_credenciais[0], aviso_credenciais[1])

        perfis_criados = []
        for r in roles_disponiveis:
            if str(r.get("id")) in roles_escolhidas:
                perfis_criados.append(r.get("nome", ""))

        flash(
            f'Pré-cadastro de "{pc.get("nome")}" promovido com sucesso! Perfis criados: {", ".join(perfis_criados)}',
            "success",
        )

        # Boas-vindas ao novo aluno (WhatsApp)
        try:
            _tel_bv = (pc.get("responsavel_financeiro_telefone") or pc.get("telefone") or "").strip()
            if _tel_bv:
                _cn = get_db_connection(); _cc = _cn.cursor()
                _cc.execute("SELECT nome FROM academias WHERE id=%s", (academia_id,))
                _row = _cc.fetchone()
                _cc.close(); _cn.close()
                _ac_nome = _row[0] if _row else ""
                from utils.whatsapp_lembretes import enviar_evento
                enviar_evento(academia_id, "boas_vindas", _tel_bv, {
                    "nome": ((pc.get("responsavel_financeiro_nome") or pc.get("nome") or "").split(" ")[0]),
                    "aluno": pc.get("nome") or "",
                    "academia": _ac_nome,
                })
        except Exception:
            pass
        if usuario_reaproveitado:
            flash(
                f'Já existia um usuário com este CPF ("{usuario_reaproveitado}"). '
                "O aluno foi vinculado a ele — a senha atual continua valendo e "
                "nenhuma credencial nova foi enviada.",
                "info",
            )
        elif origem_cpf == "responsavel_financeiro":
            flash(
                "O login foi criado com o CPF do responsável financeiro.",
                "info",
            )
        if aluno_criado_via_responsavel:
            flash(
                "O cadastro do aluno foi criado automaticamente e vinculado ao responsável.",
                "info",
            )
        # A ficha completa quem preenche é o próprio aluno, no primeiro acesso —
        # aqui só avisamos o que ficou pendente. O que NÃO dá para deixar para
        # depois é turma, modalidade e mensalidade: sem isso o aluno não entra
        # em chamada nem é cobrado. Por isso a promoção emenda na tela de
        # matrícula, que volta para a lista quando terminar.
        if aluno_id:
            try:
                from blueprints.aluno.alunos import campos_pendentes_autopreenchiveis

                _cn = get_db_connection(); _cc = _cn.cursor(dictionary=True)
                _cc.execute("SELECT * FROM alunos WHERE id = %s", (aluno_id,))
                _al = _cc.fetchone()
                _cc.close(); _cn.close()
                _falta = [rot for _c, rot, _col in campos_pendentes_autopreenchiveis(_al)]
                if _falta:
                    flash(
                        "Faltam dados na ficha (%s). O aluno completa no primeiro acesso; "
                        "se preferir preencher agora, abra a ficha dele."
                        % ", ".join(_falta[:5] + (["…"] if len(_falta) > 5 else [])),
                        "info",
                    )
            except Exception:
                pass
            return redirect(
                url_for(
                    "alunos.matricula_inicial",
                    aluno_id=aluno_id,
                    next=url_for("precadastro.lista", academia_id=academia_id),
                )
            )
        return redirect(url_for("precadastro.lista", academia_id=academia_id))

    except Exception as e:
        conn.rollback()
        cur.close()
        conn.close()
        current_app.logger.error(f"Erro ao promover pré-cadastro: {e}")
        flash(_erro_legivel(e), "danger")
        return redirect(url_for("precadastro.promover", precadastro_id=precadastro_id))


# Rotas de rotas_publicas.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_publicas import (  # noqa: E402,F401
    _link_curto_matricula, _salvar_foto_visitante_base64, _salvar_foto_visitante_file,
    _token_curto_matricula, aula_experimental_publica, form_publico, landing,
    matricula_publica, pagar_matricula, validar_cupom_publico,
)


# Rotas de rotas_matricula.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_matricula import (  # noqa: E402,F401
    _cupons_ativos, _quer_parcial, _regerar_cobranca_matricula, cupom_excluir,
    cupom_toggle, cupons, matricula_pagamento, matricula_reenviar_email,
    matricula_registrar_pagamento, matricula_trocar_cupom, salvar_valor_matricula,
)
