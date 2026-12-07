# ======================================================
# 🧩 Blueprint: Alunos (CRUD) - Versão RBAC + Modalidades N:N
# ======================================================

from flask import (
    render_template,
    request,
    redirect,
    url_for,
    flash,
    Blueprint,
    current_app,
    session,
    jsonify,
    abort,
)
from flask_login import login_required, current_user
from config import get_db_connection
from utils.planos_modalidade import filtrar_contexto as filtrar_planos
from utils.modalidades import filtro_visibilidade_sql
from utils.upload_seguro import validar_upload, nome_seguro, UploadInvalido
from utils.alunos_academias import (
    filtro_alunos_da_academia,
    sincronizar_principal,
    aluno_vinculado_a_academia,
)
from datetime import datetime, date
from dateutil.relativedelta import relativedelta
import os
import base64
import unicodedata
from urllib.parse import parse_qs, urlparse

from utils.permissoes import somente_gestao_alunos
from utils.faixa_branca import faixa_eh_branca, graduacao_eh_branca, marcar_brancas
from utils import campos_obrigatorios_aluno as campos_obrig
from utils import graduacao_modalidade as grad_mod
bp_alunos = Blueprint("alunos", __name__, url_prefix="/alunos")


# Aluno, responsável e visitante não entram aqui nem digitando a URL:
# a maioria destas rotas tinha só `@login_required`.
bp_alunos.before_request(somente_gestao_alunos())

def _get_academias_ids():
    """Academias acessíveis. Regra única em utils/academias_usuario, com uma
    exceção daqui: no modo associação, o gestor de associação vê todas as
    academias DA ASSOCIAÇÃO dele (lista de alunos + filtro), mesmo sem vínculo
    com cada uma. Antes eram todas as do sistema, inclusive academias
    independentes (outros clientes)."""
    id_assoc = getattr(current_user, "id_associacao", None)
    if (session.get("modo_painel") == "associacao" and current_user.has_role("gestor_associacao")
            and id_assoc and not current_user.has_role("admin")):
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute("SELECT id FROM academias WHERE id_associacao = %s ORDER BY nome", (id_assoc,))
            return [r["id"] for r in cur.fetchall()]
        finally:
            cur.close()
            conn.close()
    from utils.academias_usuario import academias_ids
    return academias_ids()


def _academia_do_gestor():
    """Academia que o gestor/professor está operando: a aberta na sessão.

    O `usuarios.id_academia` do cadastro só serve quando não há uma aberta.
    Desde que os papéis passaram a ser por academia (MM-14), ele pode apontar
    para outra academia — o gestor da 14 tinha id_academia = 1 e recebia
    "sem permissão para editar este aluno" em todos os alunos dele.
    """
    from utils.acesso_academia import academia_atual
    return academia_atual() or getattr(current_user, "id_academia", None)


def _pode_gerenciar_aluno_academia(id_academia):
    if not id_academia:
        return False
    if current_user.has_role("admin"):
        return True
    ids = set(_get_academias_ids() or [])
    try:
        iac = int(id_academia)
    except (TypeError, ValueError):
        return False
    if iac in ids:
        return True
    if session.get("modo_painel") == "academia":
        try:
            uid_acad = int(_academia_do_gestor() or 0)
        except (TypeError, ValueError):
            uid_acad = 0
        if uid_acad == iac and (
            current_user.has_role("gestor_academia") or current_user.has_role("professor")
        ):
            return True
    return False


def _pode_transferir_aluno_academia_modo_associacao():
    """Transferência entre academias da mesma associação: só no painel modo associação."""
    if session.get("modo_painel") != "associacao":
        return False
    return current_user.has_role("gestor_associacao") or current_user.has_role("admin")


# ======================================================
# FUNÇÕES UTILITÁRIAS
# ======================================================

def _eh_responsavel_aluno(cursor, usuario_id, aluno_id):
    """Verifica se o usuário é responsável pelo aluno (via responsavel_alunos)."""
    if not usuario_id or not aluno_id:
        return False
    try:
        cursor.execute(
            "SELECT 1 FROM responsavel_alunos WHERE usuario_id = %s AND aluno_id = %s LIMIT 1",
            (usuario_id, aluno_id),
        )
        return cursor.fetchone() is not None
    except Exception:
        return False


def allowed_file(filename):
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif"}
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def validar_cpf(cpf):
    """
    Validação de CPF (apenas dígitos).
    """
    if not cpf:
        return False
    cpf = "".join(filter(str.isdigit, str(cpf)))
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False

    soma = 0
    for i in range(9):
        soma += int(cpf[i]) * (10 - i)
    dig1 = 0 if (soma % 11) < 2 else 11 - (soma % 11)
    if dig1 != int(cpf[9]):
        return False

    soma = 0
    for i in range(10):
        soma += int(cpf[i]) * (11 - i)
    dig2 = 0 if (soma % 11) < 2 else 11 - (soma % 11)
    return dig2 == int(cpf[10])


def _clean_str(valor):
    """Retorna None se vazio, 'None', 'null' ou só espaços, senão strip do valor."""
    if valor is None:
        return None
    s = str(valor).strip()
    if not s or s.lower() in ("none", "null", "undefined"):
        return None
    return s


def normalizar_cpf(valor):
    if not valor:
        return None
    digits = "".join(filter(str.isdigit, str(valor)))
    if not digits:
        return None
    if len(digits) == 11:
        return f"{digits[0:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:11]}"
    return str(valor).strip()


def salvar_imagem_base64(data_url, prefix):
    """
    Recebe dataURL (data:image/png;base64,...) e salva em static/uploads.
    Retorna apenas o nome do arquivo (para gravar no banco).
    """
    if not data_url:
        return None

    try:
        if "," in data_url:
            header, encoded = data_url.split(",", 1)
        else:
            encoded = data_url
        img_data = base64.b64decode(encoded)
    except Exception:
        return None

    # Sufixo aleatório: /static/uploads é público, e id + data/hora (o padrão
    # antigo) dava para adivinhar a foto de qualquer aluno (muitos menores).
    import uuid
    filename = f"{prefix}_{datetime.now().strftime('%Y%m%d')}_{uuid.uuid4().hex[:16]}.png"
    upload_folder = os.path.join(current_app.root_path, "static", "uploads")
    os.makedirs(upload_folder, exist_ok=True)
    filepath = os.path.join(upload_folder, filename)

    with open(filepath, "wb") as f:
        f.write(img_data)

    return filename


def _contexto_mensagens(aluno):
    """Dados da aba de mensagens da ficha. Nunca derruba a ficha por falha."""
    vazio = {"msg_modelos": [], "msg_conectado": False, "msg_telefone": "",
             "msg_destinatario": "", "msg_faltas": 0, "msg_periodo": ""}
    try:
        from utils import whatsapp_templates as tpl
        from utils import whatsapp_aluno as wa
        from utils import whatsapp as wpp

        academia_id = aluno.get("id_academia")
        salvos = tpl.carregar(academia_id)
        # Só o que está ativo entra na lista: oferecer um modelo desativado
        # para depois recusar no envio seria uma promessa vazia.
        modelos = [{"tipo": t, "label": tpl.TIPOS[t]["label"],
                    "texto": salvos[t]["texto"]}
                   for t in tpl.ORDEM if salvos.get(t, {}).get("ativo")]
        tel, quem = wa.destinatario(aluno)
        faltas, periodo = wa.contar_faltas(aluno.get("id"))
        return {"msg_modelos": modelos,
                "msg_conectado": wpp.status(academia_id).get("status") == "open",
                "msg_telefone": tel, "msg_destinatario": quem,
                "msg_faltas": faltas, "msg_periodo": periodo}
    except Exception:
        return vazio


def salvar_arquivo_upload(file_storage, prefix):
    """Salva foto enviada via input[type=file] — valida extensão + magic bytes.

    Quando a foto é recusada, avisa. A versão anterior devolvia None em
    silêncio: quem escolhia um HEIC do iPhone, ou um arquivo grande demais,
    salvava o cadastro e descobria depois que a foto não tinha entrado, sem
    nenhuma pista do motivo.
    """
    if not file_storage or not file_storage.filename:
        return None
    try:
        ext = validar_upload(file_storage, categorias=["imagem"])
    except UploadInvalido as e:
        try:
            flash(f"A foto não foi salva: {e}", "warning")
        except Exception:
            pass
        return None
    filename = nome_seguro(prefix, ext)
    upload_folder = os.path.join(current_app.root_path, "static", "uploads")
    os.makedirs(upload_folder, exist_ok=True)
    file_storage.save(os.path.join(upload_folder, filename))
    return filename


# ======================================================
# 🔹 1. LISTA DE ALUNOS (com RBAC)
# ======================================================


# ======================================================
# 🔹 2. CADASTRAR ALUNO
# ======================================================


def _carregar_modalidades_form(cursor, id_acad, id_assoc):
    """Modalidades disponíveis para o formulário de aluno (cadastro/edição).
    Preferência: vínculos da academia; se a academia não tiver vínculo, cai para as
    modalidades da associação; se ainda vazio, todas as ativas visíveis. Evita que o
    campo 'Modalidades' suma quando a academia não tem vínculos configurados."""
    if not id_acad:
        cursor.execute("SELECT id, nome, descricao, ativo FROM modalidade WHERE ativo = 1 ORDER BY nome")
        return cursor.fetchall()
    extra, extra_params = filtro_visibilidade_sql(id_academia=id_acad, id_associacao=id_assoc)
    cursor.execute(
        "SELECT m.id, m.nome, m.descricao, m.ativo FROM modalidade m "
        "INNER JOIN academia_modalidades am ON am.modalidade_id = m.id "
        "WHERE am.academia_id = %s AND m.ativo = 1" + extra + " ORDER BY m.nome",
        (id_acad,) + extra_params,
    )
    mods = cursor.fetchall()
    if mods:
        return mods
    # Fallback 1: modalidades da associação (academia sem vínculos próprios)
    if id_assoc:
        cursor.execute(
            "SELECT m.id, m.nome, m.descricao, m.ativo FROM modalidade m "
            "INNER JOIN associacao_modalidades asm ON asm.modalidade_id = m.id "
            "WHERE asm.associacao_id = %s AND m.ativo = 1" + extra + " ORDER BY m.nome",
            (id_assoc,) + extra_params,
        )
        mods = cursor.fetchall()
        if mods:
            return mods
    # Fallback 2: todas as modalidades ativas visíveis neste contexto
    cursor.execute(
        "SELECT m.id, m.nome, m.descricao, m.ativo FROM modalidade m "
        "WHERE m.ativo = 1" + extra + " ORDER BY m.nome",
        extra_params,
    )
    return cursor.fetchall()


# Campos exigidos no cadastro de um aluno novo. O RG fica de fora porque nem
# todo aluno tem documento próprio; também ficam de fora o que é
# genuinamente opcional: complemento do endereço, telefones extras,
# observações, foto e os campos da integração Zempo.
#
# Na EDIÇÃO esta lista não bloqueia o salvamento — a ficha só marca o que
# está pendente, senão ninguém conseguiria corrigir um telefone de um
# cadastro antigo sem antes completar o resto.
def _valor_matricula_academia(id_academia):
    """Valor de matrícula cadastrado na academia, ou None."""
    if not id_academia:
        return None
    try:
        conn = get_db_connection(); cur = conn.cursor()
        cur.execute("SELECT valor_matricula FROM academias WHERE id = %s", (id_academia,))
        r = cur.fetchone()
        cur.close(); conn.close()
        if not r:
            return None
        return r["valor_matricula"] if isinstance(r, dict) else r[0]
    except Exception:
        return None


def _planos_mensalidade_da_academia(academia_id):
    """Planos ativos para o modal de cobrança rápida da ficha."""
    if not academia_id:
        return []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, nome, valor FROM mensalidades WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
            (academia_id,),
        )
        return filtrar_planos(cur, cur.fetchall() or [], academia_id)
    except Exception:
        return []
    finally:
        cur.close()
        conn.close()


# Lista histórica dos obrigatórios do cadastro. O que vale agora é a
# configuração de cada academia (utils/campos_obrigatorios_aluno.py, cujo
# padrão reproduz esta lista); ela continua aqui como base dos campos que o
# próprio aluno consegue completar no primeiro acesso.
CAMPOS_OBRIGATORIOS_ALUNO = (
    ("nome", "Nome completo"),
    ("data_nascimento", "Data de nascimento"),
    ("sexo", "Sexo"),
    ("cpf", "CPF"),
    ("nacionalidade", "Nacionalidade"),
    ("nome_mae", "Nome da mãe"),
    ("nome_pai", "Nome do pai"),
    ("email", "E-mail"),
    ("telefone_celular", "Telefone celular"),
    ("cep", "CEP"),
    ("endereco", "Endereço"),
    ("numero", "Número"),
    ("bairro", "Bairro"),
    ("cidade", "Cidade"),
    ("estado", "Estado"),
    ("id_academia", "Academia"),
    ("TurmaID", "Turma"),
    ("graduacao_id", "Graduação"),
    ("peso", "Peso"),
    ("responsavel_financeiro_nome", "Nome do responsável financeiro"),
    ("responsavel_financeiro_cpf", "CPF do responsável financeiro"),
    ("responsavel_financeiro_telefone", "Telefone do responsável financeiro"),
)

# Como cada campo obrigatório se chama na tabela `alunos`, para a ficha saber
# o que ainda falta num cadastro antigo. Quem não aparece aqui tem o mesmo
# nome nos dois lados.
COLUNA_DO_CAMPO_ALUNO = {
    "endereco": "rua",
    "telefone_celular": "tel_celular",
    "id_academia": "id_academia",
    "TurmaID": "TurmaID",
}


def _faixas_do_form(form, modalidades_ids):
    """{modalidade_id: graduacao_id|None} dos seletores "Faixa — <modalidade>" do formulário."""
    out = {}
    for mid in modalidades_ids or []:
        if not str(mid).strip().isdigit():
            continue
        v = (form.get(f"graduacao_mod_{int(mid)}") or "").strip()
        out[int(mid)] = int(v) if v.isdigit() else None
    return out


def _datas_do_form(form, modalidades_ids):
    """{modalidade_id: date|None} das datas "última graduação" de cada modalidade."""
    out = {}
    for mid in modalidades_ids or []:
        if not str(mid).strip().isdigit():
            continue
        v = (form.get(f"data_graduacao_mod_{int(mid)}") or "").strip()[:10]
        try:
            out[int(mid)] = datetime.strptime(v, "%Y-%m-%d").date() if v else None
        except ValueError:
            out[int(mid)] = None
    return out


def _campos_obrigatorios_faltando(form, academia_id=None, faixa_branca=False):
    """Rótulos dos campos obrigatórios que vieram vazios no formulário.

    A lista do que é obrigatório é da academia (Configurações → Campos
    obrigatórios no cadastro do aluno); sem configuração, vale o padrão de
    sempre. Ver utils/campos_obrigatorios_aluno.py.
    """
    return campos_obrig.validar(form, academia_id, faixa_branca=faixa_branca)


def _valor_do_aluno(aluno, coluna):
    return aluno.get(coluna) if isinstance(aluno, dict) else getattr(aluno, coluna, None)


def _obrigatorios_do_aluno(aluno):
    """Obrigatórios da academia do aluno; sem academia, o padrão."""
    return campos_obrig.obrigatorios(_valor_do_aluno(aluno, "id_academia"))


def campos_pendentes_do_aluno(aluno):
    """Rótulos do que falta num aluno já cadastrado (usado só para avisar).

    Segue a configuração da academia do aluno: campo que a academia dispensou
    não aparece como pendência.
    """
    if not aluno:
        return []
    obrig = _obrigatorios_do_aluno(aluno)
    pendentes = []
    chaves = [c for c, _r in campos_obrig.SEMPRE_OBRIGATORIOS] + list(campos_obrig.CHAVES_CONFIGURAVEIS)
    for campo in chaves:
        if campo not in obrig or campo == "aluno_modalidade_ids":
            continue
        coluna = COLUNA_DO_CAMPO_ALUNO.get(campo, campo)
        valor = _valor_do_aluno(aluno, coluna)
        if valor is None or str(valor).strip() == "":
            if campo == "ultimo_exame_faixa" and _aluno_na_faixa_branca(aluno):
                continue  # branca não tem data de graduação
            pendentes.append(campos_obrig.ROTULOS.get(campo, campo))
    return pendentes


def _aluno_na_faixa_branca(aluno):
    faixa = _valor_do_aluno(aluno, "faixa")
    if faixa:
        return faixa_eh_branca(faixa, _valor_do_aluno(aluno, "graduacao"))
    gid = _valor_do_aluno(aluno, "graduacao_id")
    if not gid:
        return False
    conn = get_db_connection()
    try:
        cur = conn.cursor(dictionary=True)
        return graduacao_eh_branca(cur, gid)
    finally:
        conn.close()


# O que o próprio aluno consegue completar no primeiro acesso. Academia, turma
# e graduação ficam de fora de propósito: quem decide é a secretaria, e o aluno
# não teria como saber a própria turma nem a faixa que a academia registrou.
CAMPOS_AUTOPREENCHIVEIS_ALUNO = tuple(
    (campo, rotulo)
    for campo, rotulo in CAMPOS_OBRIGATORIOS_ALUNO
    if campo not in ("id_academia", "TurmaID", "graduacao_id")
)


def campos_pendentes_autopreenchiveis(aluno):
    """(campo, rótulo, coluna) do que o aluno ainda precisa preencher sozinho.

    É o que decide se a tela de completar cadastro aparece no primeiro acesso.
    Separado de `campos_pendentes_do_aluno` porque aquele conta também o que só
    a secretaria resolve — e travar o aluno por falta de turma seria trancá-lo
    fora do sistema por algo que não está na mão dele.

    Campo que a academia do aluno dispensou não trava o primeiro acesso. A
    lista só encolhe — campo que a academia passou a exigir e que não está em
    CAMPOS_AUTOPREENCHIVEIS_ALUNO não entra, porque a tela de completar
    cadastro não tem como pedi-lo.
    """
    if not aluno:
        return []
    obrig = _obrigatorios_do_aluno(aluno)
    faltando = []
    for campo, rotulo in CAMPOS_AUTOPREENCHIVEIS_ALUNO:
        if campo not in obrig:
            continue
        coluna = COLUNA_DO_CAMPO_ALUNO.get(campo, campo)
        valor = _valor_do_aluno(aluno, coluna)
        if valor is None or str(valor).strip() == "":
            faltando.append((campo, rotulo, coluna))
    return faltando


@bp_alunos.route("/cadastrar_aluno", methods=["GET", "POST"])
@login_required
def cadastrar_aluno():
    # Permissões: apenas gestores / admin
    if not (
        current_user.has_role("gestor_academia")
        or current_user.has_role("gestor_associacao")
        or current_user.has_role("gestor_federacao")
        or current_user.has_role("admin")
    ):
        flash("Você não tem permissão para cadastrar alunos.", "danger")
        return redirect(url_for("alunos.lista_alunos"))

    back_url = request.args.get("next") or request.referrer or url_for("alunos.lista_alunos")

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    # Carregar combos (graduacoes, turmas, modalidades)
    try:
        cursor.execute(
            """
            SELECT g.*, g.modalidade_id
            FROM graduacao g
            WHERE COALESCE(g.ativo, 1) = 1
            ORDER BY COALESCE(NULLIF(g.ordem,0), g.id), g.id
            """
        )
        graduacoes = cursor.fetchall()
    except Exception:
        cursor.execute("SELECT * FROM graduacao ORDER BY id")
        graduacoes = cursor.fetchall()
    # O formulário desliga a data da última graduação quando a faixa é branca.
    marcar_brancas(graduacoes)

    acad_filtro = request.args.get("academia_id", type=int) or session.get("academia_gerenciamento_id")
    ids_acad = _get_academias_ids()
    if acad_filtro and acad_filtro in ids_acad:
        session["academia_gerenciamento_id"] = acad_filtro
        session["finance_academia_id"] = acad_filtro
    turmas = []
    try:
        if acad_filtro and acad_filtro in ids_acad:
            # Filtrar por academia específica selecionada
            cursor.execute("SELECT * FROM turmas WHERE id_academia = %s ORDER BY Nome", (acad_filtro,))
            turmas = cursor.fetchall()
        elif ids_acad:
            # Filtrar por todas as academias acessíveis ao usuário
            placeholders = ",".join(["%s"] * len(ids_acad))
            cursor.execute(f"SELECT * FROM turmas WHERE id_academia IN ({placeholders}) ORDER BY Nome", tuple(ids_acad))
            turmas = cursor.fetchall()
        # Se não houver academias acessíveis, turmas já está como lista vazia
    except Exception:
        # Em caso de erro, tentar filtrar pelas academias acessíveis
        if ids_acad:
            try:
                placeholders = ",".join(["%s"] * len(ids_acad))
                cursor.execute(f"SELECT * FROM turmas WHERE id_academia IN ({placeholders}) ORDER BY Nome", tuple(ids_acad))
                turmas = cursor.fetchall()
            except Exception:
                turmas = []

    id_acad_modalidade = acad_filtro or (ids_acad[0] if ids_acad else None) or getattr(current_user, "id_academia", None)
    modalidades = []
    id_assoc_modalidade = None
    try:
        if id_acad_modalidade:
            cursor.execute("SELECT id_associacao FROM academias WHERE id = %s", (id_acad_modalidade,))
            r = cursor.fetchone()
            id_assoc_modalidade = r.get("id_associacao") if r else None
            modalidades = _carregar_modalidades_form(cursor, id_acad_modalidade, id_assoc_modalidade)
        else:
            cursor.execute("SELECT id, nome, descricao, ativo FROM modalidade WHERE ativo = 1 ORDER BY nome")
            modalidades = cursor.fetchall()
    except Exception:
        cursor.execute("SELECT id, nome, descricao, ativo FROM modalidade WHERE ativo = 1 ORDER BY nome")
        modalidades = cursor.fetchall()

    # Academias disponíveis (com associação)
    academias = []
    try:
        if current_user.has_role("admin"):
            cursor.execute(
                """
                SELECT ac.id, ac.nome AS academia_nome, ass.nome AS associacao_nome,
                       ass.id AS associacao_id, ass.id_federacao
                FROM academias ac
                LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
                ORDER BY ac.nome
                """
            )
        elif current_user.has_role("gestor_federacao"):
            cursor.execute(
                """
                SELECT ac.id, ac.nome AS academia_nome, ass.nome AS associacao_nome,
                       ass.id AS associacao_id, ass.id_federacao
                FROM academias ac
                JOIN associacoes ass ON ass.id = ac.id_associacao
                WHERE ass.id_federacao = %s
                ORDER BY ac.nome
                """,
                (getattr(current_user, "id_federacao", 0),),
            )
        elif current_user.has_role("gestor_associacao"):
            cursor.execute(
                """
                SELECT ac.id, ac.nome AS academia_nome, ass.nome AS associacao_nome,
                       ass.id AS associacao_id, ass.id_federacao
                FROM academias ac
                JOIN associacoes ass ON ass.id = ac.id_associacao
                WHERE ass.id = %s
                ORDER BY ac.nome
                """,
                (getattr(current_user, "id_associacao", 0),),
            )
        elif current_user.has_role("gestor_academia") and ids_acad:
            # Gestor: academias de usuarios_academias ou id_academia
            ph = ",".join(["%s"] * len(ids_acad))
            cursor.execute(
                f"""
                SELECT ac.id, ac.nome AS academia_nome, ass.nome AS associacao_nome,
                       ass.id AS associacao_id, ass.id_federacao
                FROM academias ac
                LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
                WHERE ac.id IN ({ph})
                ORDER BY ac.nome
                """,
                tuple(ids_acad),
            )
        else:
            cursor.execute(
                """
                SELECT ac.id, ac.nome AS academia_nome, ass.nome AS associacao_nome,
                       ass.id AS associacao_id, ass.id_federacao
                FROM academias ac
                LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
                WHERE ac.id = %s
                """,
                (_academia_do_gestor() or 0,),
            )
        from blueprints.academia.routes import filtrar_academias_da_sessao

        academias = filtrar_academias_da_sessao(cursor.fetchall())
    except Exception:
        academias = []

    if request.method == "POST":
        form = request.form

        # Garantir que valores vazios sejam None (NULL no banco)
        nome = (form.get("nome", "") or "").strip() or None
        data_nascimento = form.get("data_nascimento") or None
        if data_nascimento == "":
            data_nascimento = None
        sexo = form.get("sexo") or None
        if sexo == "":
            sexo = None
        status = "ativo"
        # Campo ativo: se não informado, usa 1 (padrão da coluna não permite NULL)
        ativo_val = form.get("ativo")
        if ativo_val == "" or ativo_val is None:
            ativo = 1  # Valor padrão quando não informado
        elif ativo_val == "1" or ativo_val == "on":
            ativo = 1
        elif ativo_val == "0" or ativo_val == "off":
            ativo = 0
        else:
            ativo = 1  # Valor padrão quando não informado
        data_matricula = date.today().strftime("%Y-%m-%d")
        graduacao_id_raw = form.get("graduacao_id") or None
        if graduacao_id_raw == "":
            graduacao_id_raw = None
        graduacao_id = int(graduacao_id_raw) if (graduacao_id_raw and str(graduacao_id_raw).isdigit()) else None
        TurmaID = form.get("TurmaID") or None
        if TurmaID == "":
            TurmaID = None

        # _clean_str já retorna None para valores vazios
        nacionalidade = _clean_str(form.get("nacionalidade"))
        nome_pai = _clean_str(form.get("nome_pai"))
        nome_mae = _clean_str(form.get("nome_mae"))

        cpf = normalizar_cpf(form.get("cpf"))
        rg = _clean_str(form.get("rg"))
        orgao_emissor = _clean_str(form.get("orgao_emissor"))
        rg_data_emissao = form.get("rg_data_emissao") or None
        if rg_data_emissao == "":
            rg_data_emissao = None

        cep = _clean_str(form.get("cep"))
        endereco = _clean_str(form.get("endereco"))  # mapeado para 'rua'
        numero = _clean_str(form.get("numero"))
        complemento = _clean_str(form.get("complemento"))
        bairro = _clean_str(form.get("bairro"))
        cidade = _clean_str(form.get("cidade"))
        estado = _clean_str(form.get("estado"))

        responsavel_nome = _clean_str(form.get("responsavel_nome"))
        responsavel_parentesco = _clean_str(
            form.get("responsavel_parentesco") or form.get("responsavel_grau_parentesco")
        )

        email = _clean_str(form.get("email"))
        telefone_celular = _clean_str(form.get("telefone_celular"))
        telefone_residencial = _clean_str(form.get("telefone_residencial"))
        telefone_comercial = _clean_str(form.get("telefone_comercial"))
        telefone_outro = _clean_str(form.get("telefone_outro"))

        peso_str = form.get("peso") or None
        peso = None
        if peso_str and peso_str != "":
            try:
                peso = float(str(peso_str).replace(",", "."))
            except (ValueError, TypeError):
                peso = None

        ultimo_exame_faixa = form.get("ultimo_exame_faixa") or None
        if ultimo_exame_faixa == "":
            ultimo_exame_faixa = None

        zempo = _clean_str(form.get("zempo"))
        data_cadastro_zempo = form.get("data_cadastro_zempo") or None
        if data_cadastro_zempo == "":
            data_cadastro_zempo = None
        cadastro_zempo = form.get("cadastro_zempo") == "1"

        responsavel_financeiro_nome = _clean_str(form.get("responsavel_financeiro_nome"))
        responsavel_financeiro_cpf = normalizar_cpf(form.get("responsavel_financeiro_cpf"))
        responsavel_financeiro_telefone = _clean_str(form.get("responsavel_financeiro_telefone"))

        observacoes = _clean_str(form.get("observacoes"))

        id_academia = form.get("id_academia") or _academia_do_gestor()
        modalidades_ids_raw = request.form.getlist("aluno_modalidade_ids")
        # Validar: só aceitar modalidades ofertadas pela academia
        modalidades_ids = []
        if id_academia and modalidades_ids_raw:
            cursor.execute(
                "SELECT modalidade_id FROM academia_modalidades WHERE academia_id = %s",
                (id_academia,),
            )
            ids_validos = {r["modalidade_id"] for r in cursor.fetchall()}
            modalidades_ids = [int(x) for x in modalidades_ids_raw if str(x).strip().isdigit() and int(x) in ids_validos]
        else:
            modalidades_ids = [int(x) for x in modalidades_ids_raw if str(x).strip().isdigit()]
        # Academia de uma modalidade só: o aluno entra nela mesmo sem marcar.
        if not modalidades_ids and id_academia:
            cursor.execute(
                "SELECT modalidade_id FROM academia_modalidades WHERE academia_id = %s",
                (id_academia,),
            )
            unicas = [r["modalidade_id"] for r in cursor.fetchall()]
            if len(unicas) == 1:
                modalidades_ids = unicas

        # Graduação só pode ser genérica (modalidade_id NULL) ou da modalidade selecionada.
        if graduacao_id:
            try:
                cursor.execute("SELECT modalidade_id FROM graduacao WHERE id = %s", (graduacao_id,))
                g_sel = cursor.fetchone()
                if not g_sel:
                    graduacao_id = None
                else:
                    mod_grad = g_sel.get("modalidade_id")
                    if mod_grad is not None and int(mod_grad) not in modalidades_ids:
                        graduacao_id = None
            except Exception:
                pass

        # Foto
        foto_dataurl = form.get("foto")  # base64
        foto_arquivo = request.files.get("foto_arquivo")
        id_associacao = getattr(current_user, "id_associacao", None)
        id_federacao = getattr(current_user, "id_federacao", None)
        if id_academia:
            cursor.execute(
                """
                SELECT ac.id_associacao, ass.id_federacao
                FROM academias ac
                LEFT JOIN associacoes ass ON ass.id = ac.id_associacao
                WHERE ac.id = %s
                """,
                (id_academia,),
            )
            row = cursor.fetchone()
            if row:
                id_associacao = row.get("id_associacao")
                id_federacao = row.get("id_federacao")

        cursor.execute("SHOW COLUMNS FROM alunos")
        colunas_alunos = {row["Field"] for row in cursor.fetchall()}

        # Faixa branca não é graduação — o aluno começa nela —, então não tem
        # data. Forçado aqui porque o JS que desliga o campo é contornável.
        faixa_branca = graduacao_eh_branca(cursor, graduacao_id)
        if faixa_branca:
            ultimo_exame_faixa = None

        # Cadastro novo exige a ficha completa — o que é "completa" é a academia
        # quem define (Configurações). A checagem é aqui, e não só no
        # `required` do HTML, porque o navegador é contornável.
        obrig_form = campos_obrig.obrigatorios(id_academia)
        faltando = campos_obrig.validar(form, id_academia, faixa_branca=faixa_branca, obrig=obrig_form)
        # CPF de quem já tem cadastro: não é cadastro novo, é matrícula da mesma
        # pessoa — os obrigatórios do cadastro não se aplicam (o aviso abaixo
        # cuida, e exige nome e nascimento conferindo).
        if faltando and validar_cpf(cpf):
            cursor.execute(
                "SELECT 1 FROM alunos WHERE REPLACE(REPLACE(REPLACE(cpf, '.', ''), '-', ''), ' ', '') = %s LIMIT 1",
                ("".join(filter(str.isdigit, str(cpf))),))
            if cursor.fetchone():
                faltando = []
        if faltando:
            flash(
                "Complete o cadastro antes de salvar. Falta preencher: "
                + ", ".join(faltando)
                + ".",
                "danger",
            )
            db.close()
            return render_template(
                "alunos/cadastro_aluno.html",
                graduacoes=graduacoes,
                turmas=turmas,
                modalidades=modalidades,
                academias=academias,
                back_url=back_url,
                form_data=form,
                academia_selecionada=form.get("id_academia") or request.args.get("academia_id"),
                aluno=None,
                obrigatorios=obrig_form,
            )

        # Regra: CPF obrigatório (aluno ou responsável financeiro)
        cpf_aluno_valido = validar_cpf(cpf)
        cpf_resp_valido = validar_cpf(responsavel_financeiro_cpf)

        # A regra dos CPFs vale enquanto a academia exigir algum dos dois: com
        # ambos dispensados, não há CPF a validar.
        exige_cpf = "cpf" in obrig_form or "responsavel_financeiro_cpf" in obrig_form
        if exige_cpf and not (cpf_aluno_valido or cpf_resp_valido):
            flash(
                "Informe CPF válido do aluno ou do responsável financeiro.",
                "danger",
            )
            db.close()
            return render_template(
                "alunos/cadastro_aluno.html",
                graduacoes=graduacoes,
                turmas=turmas,
                modalidades=modalidades,
                academias=academias,
                back_url=back_url,
                form_data=form,
                academia_selecionada=form.get("id_academia") or request.args.get("academia_id"),
                aluno=None,
                obrigatorios=obrig_form,
            )

        # O telefone do responsável financeiro (usado nas cobranças online) era
        # checado à parte aqui; agora é um campo da configuração da academia e
        # entra no `validar` acima — padrão continua obrigatório.

        if cpf_aluno_valido:
            cpf_digits = "".join(filter(str.isdigit, str(cpf)))
            cursor.execute(
                """
                SELECT id, nome, cpf, data_nascimento
                FROM alunos
                WHERE REPLACE(REPLACE(REPLACE(cpf, '.', ''), '-', ''), ' ', '') = %s
                """,
                (cpf_digits,),
            )
            existente = cursor.fetchone()
            if existente:
                # Uma pessoa, várias matrículas: CPF existente não bloqueia mais.
                from utils.alunos_academias import matricular_pessoa_existente, mesma_pessoa
                acad_destino = int(id_academia) if str(id_academia or "").isdigit() else None
                if acad_destino and aluno_vinculado_a_academia(cursor, existente["id"], acad_destino):
                    db.close()
                    flash(f'{existente["nome"]} já é aluno(a) desta academia — abrimos o cadastro dele(a).',
                          "info")
                    return redirect(url_for("alunos.ficha_aluno", aluno_id=existente["id"],
                                            academia_id=acad_destino))
                confere = mesma_pessoa(existente, nome, data_nascimento)
                if str(form.get("vincular_existente") or "") == str(existente["id"]) and acad_destino:
                    if confere:
                        ok_v, msg_v = matricular_pessoa_existente(
                            cursor, existente["id"], acad_destino,
                            modalidades_ids=modalidades_ids,
                            turma_ids=[TurmaID] if TurmaID else [],
                            faixas=_faixas_do_form(form, modalidades_ids),
                            datas=_datas_do_form(form, modalidades_ids),
                            usuario_id=current_user.id,
                        )
                        if ok_v:
                            db.commit()
                            db.close()
                            flash(f'{existente["nome"]} já tinha cadastro: foi matriculado(a) nesta '
                                  "academia, sem duplicar a pessoa.", "success")
                            return redirect(url_for("alunos.ficha_aluno", aluno_id=existente["id"],
                                                    academia_id=acad_destino))
                        flash(msg_v, "danger")
                    else:
                        flash("O nome e a data de nascimento informados não conferem com o cadastro "
                              "deste CPF. Confira os dados com o aluno.", "danger")
                # Sem dados da outra academia: só o nome e o ano, para a secretaria
                # reconhecer a pessoa.
                nasc = existente.get("data_nascimento")
                cpf_existente = {
                    "id": existente["id"], "nome": existente["nome"],
                    "ano": nasc.year if hasattr(nasc, "year") else (str(nasc)[:4] if nasc else ""),
                    "confere": confere,
                }
                db.close()
                return render_template(
                    "alunos/cadastro_aluno.html",
                    graduacoes=graduacoes,
                    turmas=turmas,
                    modalidades=modalidades,
                    academias=academias,
                    back_url=back_url,
                    form_data=form,
                    academia_selecionada=form.get("id_academia") or request.args.get("academia_id"),
                    aluno=None,
                    obrigatorios=obrig_form, cpf_existente=cpf_existente,
                )

        # Regra: aluno menor precisa CPF válido do responsável financeiro
        try:
            nasc_data = (
                datetime.strptime(data_nascimento, "%Y-%m-%d").date()
                if data_nascimento
                else None
            )
        except Exception:
            nasc_data = None

        if nasc_data:
            hoje = date.today()
            idade = hoje.year - nasc_data.year - (
                (hoje.month, hoje.day) < (nasc_data.month, nasc_data.day)
            )
            if idade < 18 and "responsavel_financeiro_cpf" in obrig_form and not cpf_resp_valido:
                flash(
                    "Aluno menor: informe CPF válido do responsável financeiro.",
                    "danger",
                )
                db.close()
                return render_template(
                    "alunos/cadastro_aluno.html",
                    graduacoes=graduacoes,
                    turmas=turmas,
                    modalidades=modalidades,
                    academias=academias,
                    back_url=back_url,
                    form_data=form,
                    academia_selecionada=form.get("id_academia") or request.args.get("academia_id"),
                    aluno=None,
                    obrigatorios=obrig_form,
                )

        if not cadastro_zempo:
            zempo = None
            data_cadastro_zempo = None

        try:
            # 1) Inserir aluno sem foto (para pegar o ID)
            cursor_insert = db.cursor()
            cursor_insert.execute(
                """
                INSERT INTO alunos (
                    nome, data_nascimento, sexo,
                    status, ativo, data_matricula,
                    graduacao_id, peso, zempo,
                    telefone, email, observacoes, ultimo_exame_faixa,
                    TurmaID, cpf, id_academia, id_associacao, id_federacao,
                    nome_pai, nome_mae, responsavel_nome, responsavel_parentesco,
                    nacionalidade, rg, orgao_emissor, rg_data_emissao,
                    cep, rua, numero, complemento, bairro, cidade, estado,
                    tel_residencial, tel_comercial, tel_celular, tel_outro,
                    responsavel_financeiro_nome, responsavel_financeiro_cpf,
                    responsavel_financeiro_telefone
                )
                VALUES (
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s,
                    %s
                )
                """,
                (
                    nome,
                    data_nascimento,
                    sexo,
                    status,
                    ativo,
                    data_matricula,
                    graduacao_id,
                    peso,
                    zempo,
                    telefone_celular,  # telefone principal
                    email,
                    observacoes,
                    ultimo_exame_faixa,
                    TurmaID,
                    cpf,
                    id_academia,
                    id_associacao,
                    id_federacao,
                    nome_pai,
                    nome_mae,
                    responsavel_nome,
                    responsavel_parentesco,
                    nacionalidade,
                    rg,
                    orgao_emissor,
                    rg_data_emissao,
                    cep,
                    endereco,
                    numero,
                    complemento,
                    bairro,
                    cidade,
                    estado,
                    telefone_residencial,
                    telefone_comercial,
                    telefone_celular,
                    telefone_outro,
                    responsavel_financeiro_nome,
                    responsavel_financeiro_cpf,
                    responsavel_financeiro_telefone,
                ),
            )
            aluno_id = cursor_insert.lastrowid

            # 2) Modalidades (N:N)
            if modalidades_ids:
                for mid in modalidades_ids:
                    if mid:
                        cursor_insert.execute(
                            """
                            INSERT IGNORE INTO aluno_modalidades (aluno_id, modalidade_id)
                            VALUES (%s, %s)
                            """,
                            (aluno_id, mid),
                        )
            # Faixa de cada modalidade (judô e jiu-jitsu não se misturam).
            if modalidades_ids:
                _cd = db.cursor(dictionary=True)   # mesma conexão, mesma transação
                grad_mod.gravar_faixas(_cd, aluno_id, _faixas_do_form(request.form, modalidades_ids),
                                   _datas_do_form(request.form, modalidades_ids))
                _cd.close()

            # 3) Foto (se enviada)
            foto_filename = None
            if foto_dataurl:
                foto_filename = salvar_imagem_base64(foto_dataurl, f"aluno_{aluno_id}")
            elif foto_arquivo:
                foto_filename = salvar_arquivo_upload(
                    foto_arquivo, f"aluno_{aluno_id}"
                )

            if foto_filename:
                cursor_insert.execute(
                    "UPDATE alunos SET foto=%s WHERE id=%s",
                    (foto_filename, aluno_id),
                )

            if "data_cadastro_zempo" in colunas_alunos:
                cursor_insert.execute(
                    "UPDATE alunos SET data_cadastro_zempo=%s WHERE id=%s",
                    (data_cadastro_zempo, aluno_id),
                )

            db.commit()

            # Boas-vindas no WhatsApp — o pré-cadastro público já fazia isso; quem
            # cadastra por dentro do sistema também deve avisar o aluno.
            avisado = False
            try:
                from utils.whatsapp_lembretes import enviar_boas_vindas_aluno
                avisado = enviar_boas_vindas_aluno(aluno_id)
            except Exception:
                pass

            flash(f'Aluno "{nome}" cadastrado com sucesso!'
                  + (" Boas-vindas enviadas no WhatsApp." if avisado else ""), "success")
            redirect_url = request.form.get("next") or back_url
            return redirect(redirect_url)

        except Exception as e:
            db.rollback()
            msg = str(e)
            if "Duplicate entry" in msg and (
                "responsavel_financeiro" in msg.lower() or "financeiro_cpf" in msg.lower()
            ):
                flash(
                    "O banco ainda impede usar o mesmo CPF de responsável financeiro em mais de um aluno. "
                    "Execute no servidor: .venv/bin/python migrations/executar_drop_unique_responsavel_financeiro_cpf.py",
                    "danger",
                )
            elif "Duplicate entry" in msg and "unq_cpf" in msg:
                flash(
                    "CPF do aluno já está cadastrado para outro aluno. Cada aluno deve ter CPF próprio; "
                    "o CPF do pai/mãe vai apenas no campo do responsável financeiro.",
                    "danger",
                )
            else:
                flash(f"Erro ao cadastrar aluno: {e}", "danger")
            academia_selecionada = form.get("id_academia") or request.args.get("academia_id")
            db.close()
            return render_template(
                "alunos/cadastro_aluno.html",
                graduacoes=graduacoes,
                turmas=turmas,
                modalidades=modalidades,
                academias=academias,
                back_url=back_url,
                form_data=form,
                academia_selecionada=academia_selecionada,
                aluno=None,
                obrigatorios=obrig_form,
            )

    academia_selecionada = (
        request.args.get("academia_id")
        or session.get("academia_gerenciamento_id")
        or (ids_acad[0] if ids_acad else None)
        or getattr(current_user, "id_academia", None)
    )

    db.close()
    return render_template(
        "alunos/cadastro_aluno.html",
        graduacoes=graduacoes,
        turmas=turmas,
        modalidades=modalidades,
        academias=academias,
        back_url=back_url,
        academia_selecionada=academia_selecionada,
        aluno=None,
        obrigatorios=campos_obrig.obrigatorios(academia_selecionada),
    )


# ======================================================
# 🔹 FICHA DO ALUNO (somente leitura) — usada no modo Associação
# ======================================================
MESES_FICHA = ["", "janeiro", "fevereiro", "março", "abril", "maio", "junho",
               "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]

# Telas que não servem como destino de "voltar": levam de volta à própria
# ficha, são o documento de impressão aberto a partir dela, ou são rotas de
# ação (POST) que só existem para gravar e redirecionar. Sem essa lista, gerar
# uma cobrança pela ficha fazia o referrer virar a rota da ação e o botão
# Voltar passava a apontar para ela.
_ROTAS_SEM_VOLTA = (
    "/alunos/ficha/",
    "/presencas/relatorio/",
    "/financeiro/mensalidades/gerar-cobranca",
    "/financeiro/mensalidades/registrar-pagamento",
    "/financeiro/mensalidades/cancelar-cobranca",
    "/financeiro/aluno/",
)


def _voltar_da_ficha():
    """Destino do botão Voltar. `next` manda; o referrer só entra se for interno
    e não devolver o usuário à ficha ou ao relatório — senão o botão fica preso
    num vaivém entre as duas telas."""
    destino = request.args.get("next")
    if not destino:
        ref = request.referrer or ""
        if ref:
            partes = urlparse(ref)
            mesmo_host = not partes.netloc or partes.netloc == urlparse(request.url).netloc
            caminho = partes.path or ""
            if mesmo_host and not caminho.startswith(_ROTAS_SEM_VOLTA):
                destino = caminho + (("?" + partes.query) if partes.query else "")
    # Só caminho relativo: evita virar redirecionamento para fora do sistema.
    if not destino or not destino.startswith("/") or destino.startswith("//"):
        return url_for("alunos.lista_alunos")
    return destino


def _academia_do_next(destino):
    """`academia_id` da lista de onde a ficha foi aberta (?next=/alunos/lista_alunos?academia_id=14)."""
    try:
        valor = parse_qs(urlparse(destino or "").query).get("academia_id", [""])[0]
        return int(valor) if valor else None
    except (ValueError, TypeError):
        return None


def _graduacao_aluno_permitido(cur, aluno_id):
    """True se o usuário pode lançar/apagar faixa deste aluno.

    Lista de academias vazia NEGA (antes liberava tudo: professor sem
    usuarios_academias mexia na faixa de qualquer aluno). Vale a academia
    principal ou o vínculo adicional (alunos_academias).
    """
    if current_user.has_role("admin"):
        return True
    ids = _get_academias_ids() or []
    if not ids:
        return False
    marcas = ", ".join(["%s"] * len(ids))
    cur.execute(
        f"""SELECT 1 FROM alunos a
            WHERE a.id = %s
              AND (a.id_academia IN ({marcas})
                   OR EXISTS (SELECT 1 FROM alunos_academias aa
                              WHERE aa.aluno_id = a.id AND aa.academia_id IN ({marcas})))
            LIMIT 1""",
        tuple([aluno_id] + list(ids) + list(ids)))
    return cur.fetchone() is not None


@bp_alunos.route("/ficha/<int:aluno_id>/graduacao", methods=["POST"])
@login_required
def registrar_graduacao(aluno_id):
    """Lança uma graduação no histórico do aluno e atualiza a faixa atual.

    Antes só existia a edição do aluno, que troca a faixa ATUAL e não guarda de
    onde ela veio — e a ficha, por não ter histórico, completava a lista com uma
    "Faixa Branca" na data da matrícula, inventada. Aqui a graduação vira um
    registro com data própria: quem chegou graduado lança o que já tinha, e cada
    promoção seguinte entra na linha do tempo.

    A faixa atual do cadastro só é atualizada quando a graduação lançada é a mais
    recente do aluno — lançar uma faixa antiga não pode rebaixá-lo.
    """
    destino = request.referrer or url_for("alunos.ficha_aluno", aluno_id=aluno_id)
    graduacao_id = request.form.get("graduacao_id", type=int)
    data_raw = (request.form.get("data") or "").strip()
    origem = (request.form.get("origem") or "Registro manual").strip()[:40]
    observacao = (request.form.get("observacao") or "").strip()[:255] or None

    if not graduacao_id or not data_raw:
        flash("Informe a faixa e a data da graduação.", "danger")
        return redirect(destino)
    try:
        data_grad = date.fromisoformat(data_raw[:10])
    except ValueError:
        flash("Data de graduação inválida.", "danger")
        return redirect(destino)
    if data_grad > date.today():
        flash("A data da graduação não pode ser no futuro.", "danger")
        return redirect(destino)

    db = get_db_connection()
    cur = db.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, nome, id_academia, data_matricula FROM alunos WHERE id = %s", (aluno_id,))
        al = cur.fetchone()
        if not al:
            flash("Aluno não encontrado.", "danger")
            return redirect(destino)
        if not _graduacao_aluno_permitido(cur, aluno_id):
            flash("Sem permissão para este aluno.", "danger")
            return redirect(destino)

        cur.execute("SELECT id, faixa, graduacao FROM graduacao WHERE id = %s", (graduacao_id,))
        g = cur.fetchone()
        if not g:
            flash("Faixa inválida.", "danger")
            return redirect(destino)
        # Faixa branca não se registra: o aluno começa nela, não há graduação
        # nem data a lançar (e o histórico exige data). O select do modal já
        # não oferece a branca; isto cobre quem chegar aqui por fora dele.
        if faixa_eh_branca(g.get("faixa"), g.get("graduacao")):
            flash("Faixa branca não é graduação — o aluno já começa nela, sem data. "
                  "Para colocar o aluno na branca, edite o cadastro.", "warning")
            return redirect(destino)

        cur.execute(
            """INSERT INTO aluno_graduacao
                   (aluno_id, graduacao_id, faixa, grau, data, origem, observacao, registrado_por)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (aluno_id, g["id"], g.get("faixa") or "", g.get("graduacao") or None,
             data_grad, origem, observacao, getattr(current_user, "id", None)),
        )

        # Faixa atual só muda se esta for a graduação mais recente do aluno NA
        # MODALIDADE dela: uma graduação de jiu-jitsu não impede a de judô.
        cur.execute(
            """SELECT MAX(ag.data) AS ultima FROM aluno_graduacao ag
               LEFT JOIN graduacao gx ON gx.id = ag.graduacao_id
               WHERE ag.aluno_id = %s
                 AND (gx.modalidade_id <=> (SELECT modalidade_id FROM graduacao WHERE id = %s))""",
            (aluno_id, g["id"]),
        )
        ultima = (cur.fetchone() or {}).get("ultima")
        virou_atual = ultima is None or data_grad >= ultima
        if virou_atual:
            if grad_mod.registrar(cur, aluno_id, g["id"], data_grad):
                # A faixa foi para a modalidade dela; a data acompanha só se ela
                # virou a faixa principal.
                cur.execute(
                    "UPDATE alunos SET ultimo_exame_faixa = %s WHERE id = %s AND graduacao_id = %s",
                    (data_grad, aluno_id, g["id"]),
                )
            else:
                cur.execute(
                    "UPDATE alunos SET graduacao_id = %s, ultimo_exame_faixa = %s WHERE id = %s",
                    (g["id"], data_grad, aluno_id),
                )
        db.commit()
    except Exception as e:
        db.rollback()
        current_app.logger.error(f"Erro ao registrar graduação (aluno {aluno_id}): {e}", exc_info=True)
        flash(f"Não foi possível registrar a graduação: {e}", "danger")
        return redirect(destino)
    finally:
        cur.close()
        db.close()

    rotulo = f"{g.get('faixa') or ''}{(' ' + g['graduacao']) if g.get('graduacao') else ''}".strip()
    flash(
        f"Graduação registrada: {rotulo} em {data_grad.strftime('%d/%m/%Y')}."
        + ("" if virou_atual else " A faixa atual não mudou — há graduação mais recente no histórico."),
        "success",
    )
    return redirect(destino)


@bp_alunos.route("/ficha/<int:aluno_id>/graduacao/<int:grad_id>/excluir", methods=["POST"])
@login_required
def excluir_graduacao(aluno_id, grad_id):
    """Remove uma graduação lançada por engano e reajusta a faixa atual."""
    destino = request.referrer or url_for("alunos.ficha_aluno", aluno_id=aluno_id)
    db = get_db_connection()
    cur = db.cursor(dictionary=True)
    try:
        cur.execute("SELECT id_academia FROM alunos WHERE id = %s", (aluno_id,))
        al = cur.fetchone()
        if not al:
            flash("Aluno não encontrado.", "danger")
            return redirect(destino)
        if not _graduacao_aluno_permitido(cur, aluno_id):
            flash("Sem permissão para este aluno.", "danger")
            return redirect(destino)

        # Modalidade da graduação apagada: a faixa volta dentro DELA (apagar um
        # lançamento de judô não pode deixar o aluno com a faixa de jiu-jitsu).
        cur.execute(
            """SELECT g.modalidade_id FROM aluno_graduacao ag
               LEFT JOIN graduacao g ON g.id = ag.graduacao_id
               WHERE ag.id = %s AND ag.aluno_id = %s""", (grad_id, aluno_id))
        mod_apagada = (cur.fetchone() or {}).get("modalidade_id")
        cur.execute("DELETE FROM aluno_graduacao WHERE id = %s AND aluno_id = %s", (grad_id, aluno_id))
        # A faixa atual passa a ser a graduação mais recente que sobrou NA MODALIDADE.
        cur.execute(
            """SELECT ag.graduacao_id, ag.data FROM aluno_graduacao ag
               LEFT JOIN graduacao g ON g.id = ag.graduacao_id
               WHERE ag.aluno_id = %s AND g.modalidade_id <=> %s
               ORDER BY ag.data DESC, ag.id DESC LIMIT 1""",
            (aluno_id, mod_apagada),
        )
        ult = cur.fetchone()
        if ult and ult.get("graduacao_id"):
            if grad_mod.registrar(cur, aluno_id, ult["graduacao_id"], ult["data"]):
                cur.execute(
                    "UPDATE alunos SET ultimo_exame_faixa = %s WHERE id = %s AND graduacao_id = %s",
                    (ult["data"], aluno_id, ult["graduacao_id"]),
                )
            else:
                cur.execute(
                    "UPDATE alunos SET graduacao_id = %s, ultimo_exame_faixa = %s WHERE id = %s",
                    (ult["graduacao_id"], ult["data"], aluno_id),
                )
        db.commit()
        flash("Graduação removida do histórico.", "success")
    except Exception as e:
        db.rollback()
        current_app.logger.error(f"Erro ao excluir graduação {grad_id}: {e}", exc_info=True)
        flash("Não foi possível remover a graduação.", "danger")
    finally:
        cur.close()
        db.close()
    return redirect(destino)


@bp_alunos.route("/ficha/<int:aluno_id>", methods=["GET"])
@login_required
def ficha_aluno(aluno_id):
    """Ficha read-only do aluno — carrega ao acessar (modo associação não pré-renderiza
    os detalhes na lista; abre aqui sob demanda)."""
    back_url = _voltar_da_ficha()
    db = get_db_connection()
    cur = db.cursor(dictionary=True)
    cur.execute(
        """SELECT a.*, ac.nome AS academia_nome, ass.nome AS associacao_nome,
                  fed.nome AS federacao_nome, g.faixa AS faixa, g.graduacao AS graduacao
           FROM alunos a
           LEFT JOIN academias ac ON a.id_academia = ac.id
           LEFT JOIN associacoes ass ON a.id_associacao = ass.id
           LEFT JOIN federacoes fed ON a.id_federacao = fed.id
           LEFT JOIN graduacao g ON a.graduacao_id = g.id
           WHERE a.id = %s""",
        (aluno_id,),
    )
    aluno = cur.fetchone()
    if not aluno:
        cur.close(); db.close()
        flash("Aluno não encontrado.", "danger")
        return redirect(back_url)

    # Permissão: precisa ter a academia do aluno entre as acessíveis (gestor academia/
    # associação/federação/professor) ou ser admin.
    # Aluno de mais de uma academia: vale a principal e as de alunos_academias.
    ids_acessiveis = _get_academias_ids() or []
    cur.execute("SELECT academia_id FROM alunos_academias WHERE aluno_id = %s", (aluno_id,))
    ids_do_aluno = [r["academia_id"] for r in cur.fetchall()]
    if aluno.get("id_academia") and aluno["id_academia"] not in ids_do_aluno:
        ids_do_aluno.insert(0, aluno["id_academia"])
    ids_visiveis = [i for i in ids_do_aluno if current_user.has_role("admin") or i in ids_acessiveis]
    if not (current_user.has_role("admin") or ids_visiveis):
        cur.close(); db.close()
        flash("Você não tem permissão para ver este aluno.", "danger")
        return redirect(back_url)

    # A ficha mostra os dados de UMA academia: a pedida na URL, a da lista de
    # onde se veio (`next`) ou a escolhida no gerenciamento. Antes vinham as
    # mensalidades, presenças e turmas de todas as academias do aluno juntas.
    pedidas = [
        request.args.get("academia_id", type=int),
        _academia_do_next(back_url),
        session.get("academia_gerenciamento_id"),
    ]
    academia_ficha = next((p for p in pedidas if p and p in ids_visiveis), None)
    if not academia_ficha:
        academia_ficha = (aluno.get("id_academia") if aluno.get("id_academia") in ids_visiveis
                          else (ids_visiveis[0] if ids_visiveis else aluno.get("id_academia")))
    academias_ficha = []
    if len(ids_visiveis) > 1:
        ph = ",".join(["%s"] * len(ids_visiveis))
        cur.execute(f"SELECT id, nome FROM academias WHERE id IN ({ph}) ORDER BY nome", tuple(ids_visiveis))
        academias_ficha = cur.fetchall()
    if academia_ficha and academia_ficha != aluno.get("id_academia"):
        cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_ficha,))
        aluno["academia_nome"] = (cur.fetchone() or {}).get("nome") or aluno.get("academia_nome")
    # Daqui para baixo tudo (formas, descontos, planos, WhatsApp) é da academia da ficha.
    aluno["id_academia_principal"] = aluno.get("id_academia")
    aluno["id_academia"] = academia_ficha

    # Faixa de cada modalidade (judô e jiu-jitsu separados). Com uma modalidade
    # em foco no topo, a ficha mostra só a faixa dela.
    from utils.multimodalidade import CHAVE_SESSAO as _CHAVE_MOD
    faixas_modalidade = grad_mod.faixas_por_modalidade(cur, [aluno_id]).get(aluno_id, [])
    _mod_ctx = session.get(_CHAVE_MOD)
    if _mod_ctx and any(f["modalidade_id"] == _mod_ctx for f in faixas_modalidade):
        faixas_modalidade = [f for f in faixas_modalidade if f["modalidade_id"] == _mod_ctx]

    # Turmas do aluno nesta academia
    cur.execute(
        """SELECT t.Nome AS nome, t.DiasHorario FROM aluno_turmas at
           JOIN turmas t ON t.TurmaID = at.TurmaID
           WHERE at.aluno_id = %s AND t.id_academia = %s ORDER BY t.Nome""",
        (aluno_id, academia_ficha),
    )
    turmas_aluno = cur.fetchall()
    # Modalidades do aluno
    cur.execute(
        """SELECT m.nome FROM aluno_modalidades am JOIN modalidade m ON m.id = am.modalidade_id
           WHERE am.aluno_id = %s ORDER BY m.nome""",
        (aluno_id,),
    )
    modalidades_aluno = [r["nome"] for r in cur.fetchall()]

    hoje = date.today()
    mes_ref = request.args.get("mes", type=int) or hoje.month
    ano_ref = request.args.get("ano", type=int) or hoje.year

    # Os blocos abaixo alimentam as abas da ficha. Cada um falha por conta
    # própria: um módulo sem dado não pode derrubar a ficha inteira.
    def _consulta(sql, params, um_so=False):
        try:
            cur.execute(sql, params)
            return cur.fetchone() if um_so else cur.fetchall()
        except Exception:
            return None if um_so else []

    # --- frequência do mês de referência -------------------------------
    registros_mes = _consulta(
        """SELECT p.data_presenca, p.presente, t.Nome AS turma_nome
           FROM presencas p
           LEFT JOIN turmas t ON t.TurmaID = p.turma_id
           WHERE p.aluno_id = %s AND YEAR(p.data_presenca) = %s AND MONTH(p.data_presenca) = %s
             AND t.id_academia = %s
           ORDER BY p.data_presenca""",
        (aluno_id, ano_ref, mes_ref, academia_ficha),
    )
    aulas_mes = len(registros_mes)
    presencas_mes = sum(1 for r in registros_mes if r.get("presente") == 1)
    frequencia = {
        "aulas": aulas_mes,
        "presencas": presencas_mes,
        "faltas": aulas_mes - presencas_mes,
        "percentual": round(presencas_mes * 100 / aulas_mes) if aulas_mes else None,
        "dias": [
            {"dia": r["data_presenca"].day,
             "data": r["data_presenca"].strftime("%d/%m/%Y"),
             "presente": r.get("presente") == 1}
            for r in registros_mes if r.get("data_presenca")
        ],
    }

    # --- últimas chamadas, para a aba Presença --------------------------
    presencas_recentes = _consulta(
        """SELECT p.data_presenca, p.presente, p.horario_aula, t.Nome AS turma_nome
           FROM presencas p
           LEFT JOIN turmas t ON t.TurmaID = p.turma_id
           WHERE p.aluno_id = %s AND t.id_academia = %s
           ORDER BY p.data_presenca DESC LIMIT 30""",
        (aluno_id, academia_ficha),
    )

    # --- graduações -----------------------------------------------------
    # O histórico vem de `aluno_graduacao` (registro manual) somado aos exames de
    # faixa do judô, quando houver. A matrícula entra só como marco de início.
    #
    # Antes a lista terminava sempre com "Faixa Branca — data da matrícula", o
    # que era chute: quem chegou na academia já graduado ganhava uma faixa branca
    # que nunca teve. O marco agora não afirma faixa nenhuma.
    graduacoes = []
    for g in _consulta(
        """SELECT data, faixa, grau, origem, observacao
           FROM aluno_graduacao WHERE aluno_id = %s ORDER BY data DESC, id DESC""",
        (aluno_id,),
    ):
        graduacoes.append({
            "faixa": g.get("faixa") or "",
            "grau": g.get("grau") or "",
            "data": g.get("data"),
            "origem": g.get("origem") or "Registro manual",
            "observacao": g.get("observacao") or "",
        })
    for e in _consulta(
        """SELECT Data_Exame, Graduacao_Pretendida, Resultado, Instrutor_Avaliador
           FROM examefaixa_judo WHERE ID_Aluno = %s ORDER BY Data_Exame DESC""",
        (aluno_id,),
    ):
        graduacoes.append({
            "faixa": e.get("Graduacao_Pretendida") or "",
            "grau": "",
            "data": e.get("Data_Exame"),
            "origem": e.get("Resultado") or "Exame de faixa",
            "observacao": e.get("Instrutor_Avaliador") or "",
        })
    # Sem nada lançado, mostra a graduação atual do cadastro para a ficha não
    # ficar vazia — mas identificada como cadastro, não como histórico.
    if not graduacoes and aluno.get("faixa"):
        graduacoes.append({
            "faixa": aluno.get("faixa"),
            "grau": aluno.get("graduacao") or "",
            "data": aluno.get("ultimo_exame_faixa"),
            "origem": "Graduação atual",
            "observacao": "",
        })
    graduacoes.sort(key=lambda x: (x["data"] is not None, x["data"]), reverse=True)
    if aluno.get("data_matricula"):
        graduacoes.append({
            "faixa": "", "grau": "",
            "data": aluno.get("data_matricula"),
            "origem": "Matrícula", "observacao": "",
            "marco": True,
        })

    # --- mensalidades ---------------------------------------------------
    mensalidades = _consulta(
        """SELECT ma.id, ma.mensalidade_id, ma.data_vencimento, ma.data_pagamento, ma.valor, ma.valor_pago, ma.status,
                  ma.status_pagamento, COALESCE(ma.pago_auto, 0) AS pago_auto,
                  ma.valor_original, ma.desconto_aplicado, ma.id_desconto,
                  COALESCE(ma.remover_juros, 0) AS remover_juros,
                  COALESCE(ma.ajuste_proporcional, 0) AS ajuste_proporcional,
                  COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                  COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                  COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia
           FROM mensalidade_aluno ma
           LEFT JOIN mensalidades m ON m.id = ma.mensalidade_id
           WHERE ma.aluno_id = %s AND (ma.status IS NULL OR ma.status <> 'cancelado')
             AND m.id_academia = %s
           ORDER BY ma.data_vencimento""",
        (aluno_id, academia_ficha),
    ) or []
    # Ficha mostra as PRÓXIMAS em aberto (atrasadas primeiro, depois as que vêm,
    # em ordem de vencimento) e as ÚLTIMAS já pagas/vencidas (mais recente
    # primeiro). Antes era um corte de 6 por data decrescente: um pacote de 12
    # meses empurrava o fim do pacote (12/2027) para o topo como se fosse o
    # próximo, e o próximo de verdade sumia.
    def _aberta(_m):
        return (_m.get("status_pagamento") != "pago"
                and (_m.get("status") or "pendente") != "pago")
    _proximas = [m for m in mensalidades if _aberta(m)][:3]
    _ids_prox = {m["id"] for m in _proximas}
    _ultimas = [m for m in reversed(mensalidades)
                if m["id"] not in _ids_prox
                and (not _aberta(m) or (m.get("data_vencimento") and m["data_vencimento"] < date.today()))][:4]
    for m in _proximas:
        m["grupo"] = "proximas"
    for m in _ultimas:
        m["grupo"] = "ultimas"
    mensalidades = _proximas + _ultimas
    # Status EFETIVO (determinístico), não o cru: uma pendente vencida vira
    # 'atrasado' aqui mesmo, sem depender de um job ter rodado antes. Sem isso a
    # ficha mostrava 'pendente' enquanto outras telas já mostravam 'atrasado'
    # (e o mobile chegava a exibir uma versão em cache com o status antigo).
    from blueprints.aluno.painel import _calcular_valor_com_juros_multas
    from blueprints.financeiro.routes import _aplicar_perda_desconto_atraso
    _hoje_status = date.today()
    for _m in (mensalidades or []):
        _sp = _m.get("status_pagamento")
        _st = _m.get("status")
        _venc = _m.get("data_vencimento")
        if _sp == "pendente_aprovacao":
            _m["status"] = "aguardando_confirmacao"
        elif _sp == "pago":
            _m["status"] = "pago"
        elif _st and _st != "pendente":
            _m["status"] = _st
        else:
            try:
                _vd = _venc if isinstance(_venc, date) else (date.fromisoformat(str(_venc)[:10]) if _venc else None)
            except (ValueError, TypeError):
                _vd = None
            _m["status"] = "atrasado" if (_vd and _vd < _hoje_status) else (_st or "pendente")
        # Desconto 'apenas em dia' + atrasada → perde o desconto (valor volta ao cheio).
        _aplicar_perda_desconto_atraso(_m, _hoje_status)
        # Valor com multa (2%) + juros (0,0333%/dia ≈ 1% ao mês) quando em atraso e
        # o plano aplica encargos. O valor base fica em `valor` (o modal recalcula
        # pela data do pagamento); a exibição usa `valor_com_juros`.
        # O proporcional de mudança de vencimento paga dias À FRENTE; encargos de
        # atraso não incidem sobre ele. Sai da base e volta no total — a ficha
        # tem que mostrar o mesmo número que a baixa vai cobrar.
        _prop = float(_m.get("ajuste_proporcional") or 0)
        _m_juros = dict(_m, valor=round(float(_m.get("valor") or 0) - _prop, 2)) if _prop > 0 else _m
        _total, _vo, _multa, _juros = _calcular_valor_com_juros_multas(_m_juros, _hoje_status)
        if _prop > 0 and _total is not None:
            _total = round(float(_total) + _prop, 2)
        _m["valor_com_juros"] = _total
        _m["multa_val"] = _multa
        _m["juros_val"] = _juros
        _m["tem_juros"] = bool((_multa or 0) + (_juros or 0) > 0)
    # Formas ativas da academia: alimentam o modal de baixa da ficha, o mesmo
    # do painel financeiro (financeiro_painel.mensalidades_pagar).
    formas = _consulta(
        """SELECT id, nome FROM formas_pagamento
           WHERE id_academia = %s AND COALESCE(ativo, 1) = 1
           ORDER BY ordem, nome""",
        (aluno.get("id_academia"),),
    ) if aluno.get("id_academia") else []
    # Descontos ativos da academia — alimentam o desconto no modal de baixa.
    descontos_ficha = _consulta(
        """SELECT id, nome, tipo, valor FROM descontos
           WHERE id_academia = %s AND COALESCE(ativo, 1) = 1
           ORDER BY nome""",
        (aluno.get("id_academia"),),
    ) if aluno.get("id_academia") else []
    # A baixa é uma ação de gestão da academia: professor, associação e federação
    # veem a ficha, mas não registram pagamento. A rota valida de novo.
    pode_baixar = (
        session.get("modo_painel") == "academia"
        and (current_user.has_role("gestor_academia") or current_user.has_role("admin"))
    )
    em_aberto = _consulta(
        """SELECT MIN(data_vencimento) AS proximo,
                  SUM(status = 'atrasado' OR (status = 'pendente' AND data_vencimento < CURDATE())) AS atrasadas
           FROM mensalidade_aluno
           WHERE aluno_id = %s AND status IN ('pendente', 'atrasado')
             AND mensalidade_id IN (SELECT id FROM mensalidades WHERE id_academia = %s)""",
        (aluno_id, academia_ficha), um_so=True,
    ) or {}
    # Saldo da carteira (crédito): gerado quando um pagamento com confirmação
    # automática é cancelado. Pode quitar outras mensalidades.
    _cart = _consulta(
        """SELECT COALESCE(SUM(CASE WHEN tipo='credito' THEN valor ELSE -valor END), 0) AS saldo
           FROM carteira_movimentos WHERE aluno_id = %s AND id_academia = %s""",
        (aluno_id, academia_ficha), um_so=True,
    ) or {}
    try:
        saldo_carteira = round(float(_cart.get("saldo") or 0), 2)
    except (TypeError, ValueError):
        saldo_carteira = 0.0
    financeiro = {
        "atrasadas": int(em_aberto.get("atrasadas") or 0),
        "proximo_vencimento": em_aberto.get("proximo"),
        "saldo_carteira": saldo_carteira,
    }

    # Dia de vencimento vigente: o das cobranças em aberto, que é por onde o
    # aluno paga hoje. Com tudo pago, vale o da última lançada. Prefill do
    # modal "alterar vencimento".
    _dia_venc = _consulta(
        """SELECT DAY(data_vencimento) AS dia FROM mensalidade_aluno
           WHERE aluno_id = %s AND status IN ('pendente', 'atrasado')
             AND mensalidade_id IN (SELECT id FROM mensalidades WHERE id_academia = %s)
           ORDER BY data_vencimento ASC LIMIT 1""",
        (aluno_id, academia_ficha), um_so=True,
    ) or _consulta(
        """SELECT DAY(data_vencimento) AS dia FROM mensalidade_aluno
           WHERE aluno_id = %s AND status <> 'cancelado'
             AND mensalidade_id IN (SELECT id FROM mensalidades WHERE id_academia = %s)
           ORDER BY data_vencimento DESC LIMIT 1""",
        (aluno_id, academia_ficha), um_so=True,
    ) or {}
    dia_vencimento_atual = _dia_venc.get("dia")

    # Pacote vigente: o padrão gravado numa troca e, sem ele, o da última
    # cobrança lançada. Prefill do modal "trocar pacote".
    _pac = _consulta(
        """SELECT m.id, m.nome FROM alunos a
           JOIN mensalidades m ON m.id = a.plano_mensalidade_id
           WHERE a.id = %s AND m.id_academia = %s""",
        (aluno_id, academia_ficha), um_so=True,
    ) or _consulta(
        """SELECT m.id, m.nome FROM mensalidade_aluno ma
           JOIN mensalidades m ON m.id = ma.mensalidade_id
           WHERE ma.aluno_id = %s AND ma.status <> 'cancelado' AND m.id_academia = %s
           ORDER BY ma.data_vencimento DESC, ma.id DESC LIMIT 1""",
        (aluno_id, academia_ficha), um_so=True,
    ) or {}

    # --- observações ----------------------------------------------------
    observacoes = []
    if (aluno.get("observacoes") or "").strip():
        observacoes.append({"texto": aluno["observacoes"], "autor": "Cadastro", "data": None})
    for o in _consulta(
        """SELECT observacao, responsavel_nome, atualizado_em, data_aula
           FROM presencas_observacao_aluno o
           WHERE o.aluno_id = %s AND o.observacao <> ''
             AND o.turma_id IN (SELECT TurmaID FROM turmas WHERE id_academia = %s)
           ORDER BY o.data_aula DESC LIMIT 8""",
        (aluno_id, academia_ficha),
    ):
        observacoes.append({
            "texto": o.get("observacao"),
            "autor": o.get("responsavel_nome") or "Chamada",
            "data": o.get("data_aula") or o.get("atualizado_em"),
        })

    # --- eventos --------------------------------------------------------
    eventos = _consulta(
        """SELECT evento, atividade, ambito, local_texto, data_evento
           FROM aluno_eventos WHERE aluno_id = %s ORDER BY data_evento DESC, ordem""",
        (aluno_id,),
    )

    # Catálogo de faixas para o modal de graduação. Precisa sair daqui, antes do
    # close: `_consulta` engole exceção e devolve [], então rodar depois do
    # fechamento não dava erro — dava um select vazio, sem nenhuma pista.
    # Só as faixas DAS MODALIDADES DO ALUNO, com o nome da modalidade junto.
    # Antes vinham as 36 de todas as modalidades sem distinção, e nove nomes se
    # repetem entre judô e jiu-jitsu (Branca, Azul, Verde, Roxa, Marrom, Preta…):
    # o gestor via "Branca" duas vezes sem saber qual era qual, e foi assim que
    # uma aluna de jiu-jitsu acabou com faixa de judô. Aluno sem modalidade
    # cadastrada continua vendo tudo — esconder a lista dele seria pior.
    faixas_catalogo = _consulta(
        """SELECT g.id, g.faixa, g.graduacao, md.nome AS modalidade
           FROM graduacao g
           LEFT JOIN modalidade md ON md.id = g.modalidade_id
           WHERE COALESCE(g.ativo, 1) = 1
             AND (g.modalidade_id IS NULL
                  OR NOT EXISTS (SELECT 1 FROM matricula_modalidade mm
                                  WHERE mm.aluno_id = %s AND mm.status = 'ativa')
                  OR g.modalidade_id IN (SELECT mm.modalidade_id
                                           FROM matricula_modalidade mm
                                          WHERE mm.aluno_id = %s AND mm.status = 'ativa'))
           ORDER BY md.nome, g.ordem, g.faixa, g.graduacao""",
        (aluno_id, aluno_id),
    )
    # Branca fora do modal: não é graduação e não tem data para registrar.
    faixas_catalogo = [f for f in faixas_catalogo if not faixa_eh_branca(f.get("faixa"), f.get("graduacao"))]

    cur.close(); db.close()

    def _intervalo(desde):
        """Tempo decorrido no formato curto usado no topo da ficha (2a 4m)."""
        if not desde:
            return None
        if isinstance(desde, datetime):
            desde = desde.date()
        d = relativedelta(hoje, desde)
        if d.years and d.months:
            return f"{d.years}a {d.months}m"
        if d.years:
            return f"{d.years}a"
        return f"{d.months}m"

    idade = None
    if aluno.get("data_nascimento"):
        nasc = aluno["data_nascimento"]
        if isinstance(nasc, datetime):
            nasc = nasc.date()
        idade = relativedelta(hoje, nasc).years

    return render_template(
        "alunos/ficha_aluno.html",
        aluno=aluno, turmas_aluno=turmas_aluno, modalidades_aluno=modalidades_aluno,
        # Branca não tem data de graduação: o topo diz isso em vez de "desde".
        faixa_branca=faixa_eh_branca(aluno.get("faixa"), aluno.get("graduacao")),
        frequencia=frequencia, presencas_recentes=presencas_recentes,
        graduacoes=graduacoes, mensalidades=mensalidades, financeiro=financeiro,
        formas=formas, pode_baixar=pode_baixar, descontos=descontos_ficha,
        # Planos ativos da academia: alimentam o modal que gera a cobrança sem
        # sair da ficha.
        planos_cobranca=_planos_mensalidade_da_academia(aluno.get("id_academia")),
        # Valor de matrícula da academia: pré-preenche a opção "Matrícula" do
        # mesmo modal de gerar cobrança.
        valor_matricula=_valor_matricula_academia(aluno.get("id_academia")),
        # Quantas cobranças ainda estão em aberto: é o que o botão "cancelar
        # pacote" precisa saber para aparecer e para dizer o que vai cancelar.
        mensalidades_abertas=sum(
            1 for m in (mensalidades or [])
            if (m.get("status") or "") in ("pendente", "atrasado")
        ),
        observacoes=observacoes, eventos=eventos,
        # Aba "Mensagens": modelos disponíveis, faltas do mês e se o WhatsApp
        # da academia está de pé. Tudo resolvido aqui para a aba abrir pronta.
        **_contexto_mensagens(aluno),
        hoje_iso=date.today().isoformat(),
        faixas_catalogo=faixas_catalogo,
        dia_vencimento_atual=dia_vencimento_atual,
        pacote_atual_id=_pac.get("id"), pacote_atual_nome=_pac.get("nome"),
        idade=idade, tempo_casa=_intervalo(aluno.get("data_matricula")),
        mes_ref=mes_ref, ano_ref=ano_ref,
        mes_label=MESES_FICHA[mes_ref],
        academia_id=aluno.get("id_academia"),
        academia={"id": aluno.get("id_academia"), "nome": aluno.get("academia_nome")} if aluno.get("id_academia") else None,
        academias_ficha=academias_ficha, faixas_modalidade=faixas_modalidade,
        back_url=back_url,
    )


# ======================================================
# 🔹 3. EDITAR ALUNO
# ======================================================

@bp_alunos.route("/editar_aluno/<int:aluno_id>", methods=["GET", "POST"])
@login_required
def editar_aluno(aluno_id):
    back_url = (
        request.args.get("next")
        or request.referrer
        or (url_for("painel_aluno.painel") if current_user.has_role("aluno") else url_for("alunos.lista_alunos"))
    )

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT a.*,
                   ac.nome  AS academia_nome,
                   ass.nome AS associacao_nome,
                   fed.nome AS federacao_nome
            FROM alunos a
            LEFT JOIN academias ac   ON a.id_academia = ac.id
            LEFT JOIN associacoes ass ON a.id_associacao = ass.id
            LEFT JOIN federacoes fed ON a.id_federacao = fed.id
            WHERE a.id = %s
            """,
            (aluno_id,),
        )
        aluno = cursor.fetchone()
    except Exception as e:
        if db:
            db.close()
        flash("Erro ao carregar aluno. Tente novamente.", "danger")
        if current_user.has_role("aluno"):
            return redirect(url_for("painel_aluno.painel"))
        return redirect(url_for("alunos.lista_alunos"))

    if not aluno:
        flash("Aluno não encontrado.", "danger")
        db.close()
        return redirect(url_for("alunos.lista_alunos"))

    # Permissões para editar. O gestor de academia pode editar o aluno quando este
    # tem a academia dele como principal OU como vínculo adicional (alunos_academias),
    # para que aluno compartilhado entre academias seja editável por ambas.
    pode_editar = (
        current_user.has_role("admin")
        or (
            current_user.has_role("gestor_academia")
            and aluno_vinculado_a_academia(
                cursor, aluno_id, _academia_do_gestor()
            )
        )
        or (
            current_user.has_role("aluno")
            and aluno.get("usuario_id") == current_user.id
        )
        or (
            current_user.has_role("responsavel")
            and _eh_responsavel_aluno(cursor, current_user.id, aluno_id)
        )
    )

    if not pode_editar:
        flash("Você não tem permissão para editar este aluno.", "danger")
        db.close()
        if current_user.has_role("aluno"):
            return redirect(url_for("painel_aluno.painel"))
        if current_user.has_role("responsavel"):
            return redirect(url_for("painel_responsavel.meu_perfil"))
        return redirect(url_for("alunos.lista_alunos"))

    graduacoes = []
    turmas = []
    modalidades = []
    aluno["modalidades_ids"] = []

    try:
        try:
            # Filtra inativas, mas mantém a graduação atual do aluno mesmo inativa.
            grad_atual_id = aluno.get("graduacao_id")
            if grad_atual_id:
                cursor.execute(
                    """
                    SELECT g.*, g.modalidade_id
                    FROM graduacao g
                    WHERE COALESCE(g.ativo, 1) = 1 OR g.id = %s
                    ORDER BY COALESCE(NULLIF(g.ordem,0), g.id), g.id
                    """,
                    (grad_atual_id,),
                )
            else:
                cursor.execute(
                    """
                    SELECT g.*, g.modalidade_id
                    FROM graduacao g
                    WHERE COALESCE(g.ativo, 1) = 1
                    ORDER BY COALESCE(NULLIF(g.ordem,0), g.id), g.id
                    """
                )
            graduacoes = cursor.fetchall()
        except Exception:
            cursor.execute("SELECT * FROM graduacao ORDER BY id")
            graduacoes = cursor.fetchall()
    except Exception:
        pass
    marcar_brancas(graduacoes)

    # Academia em que o aluno está sendo editado: a aberta na sessão, quando o
    # aluno é dela. Quem treina em duas academias tem turma e modalidade em
    # cada uma, e cada academia edita só as suas — o salvamento só mexe no
    # que a tela ofereceu, então o vínculo com a outra fica intacto.
    acad_form = aluno.get("id_academia")
    try:
        from utils.acesso_academia import academia_atual as _acad_atual
        _aberta = _acad_atual()
        cursor.execute("SELECT academia_id FROM alunos_academias WHERE aluno_id = %s", (aluno_id,))
        _do_aluno = {r["academia_id"] for r in cursor.fetchall()} | {aluno.get("id_academia")}
        if _aberta and _aberta in _do_aluno:
            acad_form = _aberta
    except Exception:
        pass

    try:
        # Filtrar turmas apenas das academias acessíveis ao usuário
        ids_acad = _get_academias_ids()
        if ids_acad:
            # Se o aluno já tem uma academia, usar ela se estiver acessível
            aluno_academia_id = aluno.get("id_academia")
            # Todas as academias do aluno (principal + vinculadas), limitadas ao que
            # o usuário pode ver — quem treina em duas precisa de turma em cada.
            cursor.execute(
                "SELECT academia_id FROM alunos_academias WHERE aluno_id = %s", (aluno_id,))
            ids_aluno = [r["academia_id"] for r in cursor.fetchall()]
            if aluno_academia_id and aluno_academia_id not in ids_aluno:
                ids_aluno.append(aluno_academia_id)
            ids_turmas = [i for i in ids_aluno if i in ids_acad]
            if acad_form in ids_turmas:
                ids_turmas = [acad_form]

            if ids_turmas:
                marcadores = ",".join(["%s"] * len(ids_turmas))
                cursor.execute(
                    f"""SELECT t.*, ac.nome AS academia_nome
                        FROM turmas t
                        LEFT JOIN academias ac ON ac.id = t.id_academia
                        WHERE t.id_academia IN ({marcadores})
                        ORDER BY ac.nome, t.Nome""",
                    tuple(ids_turmas))
            elif aluno_academia_id and aluno_academia_id in ids_acad:
                cursor.execute("SELECT * FROM turmas WHERE id_academia = %s ORDER BY Nome", (aluno_academia_id,))
            else:
                # Filtrar por todas as academias acessíveis
                placeholders = ",".join(["%s"] * len(ids_acad))
                cursor.execute(f"SELECT * FROM turmas WHERE id_academia IN ({placeholders}) ORDER BY Nome", tuple(ids_acad))
            turmas = cursor.fetchall()
        else:
            # Sem academias acessíveis, retornar lista vazia
            turmas = []
    except Exception:
        turmas = []

    try:
        id_acad = acad_form
        if id_acad:
            cursor.execute("SELECT id_associacao FROM academias WHERE id = %s", (id_acad,))
            r = cursor.fetchone()
            id_assoc = r.get("id_associacao") if r else None
            modalidades = _carregar_modalidades_form(cursor, id_acad, id_assoc)
        else:
            cursor.execute("SELECT id, nome, descricao, ativo FROM modalidade WHERE ativo = 1 ORDER BY nome")
            modalidades = cursor.fetchall()
    except Exception:
        modalidades = []

    try:
        cursor.execute(
            "SELECT modalidade_id FROM aluno_modalidades WHERE aluno_id = %s",
            (aluno_id,),
        )
        aluno["modalidades_ids"] = [row["modalidade_id"] for row in cursor.fetchall()]
    except Exception:
        pass

    aluno["turmas_ids"] = []
    try:
        cursor.execute(
            "SELECT TurmaID FROM aluno_turmas WHERE aluno_id = %s",
            (aluno_id,),
        )
        aluno["turmas_ids"] = [row["TurmaID"] for row in cursor.fetchall()]
    except Exception:
        pass
    if not aluno["turmas_ids"] and aluno.get("TurmaID"):
        aluno["turmas_ids"] = [aluno["TurmaID"]]

    # Mapear rua -> endereco (para o template)
    aluno["endereco"] = aluno.get("rua")

    if request.method == "POST":
        form = request.form

        nome = form.get("nome", "").strip()
        data_nascimento = form.get("data_nascimento") or None
        sexo = form.get("sexo") or None
        data_matricula = aluno.get("data_matricula")
        graduacao_id_raw = form.get("graduacao_id") or None
        graduacao_id = int(graduacao_id_raw) if (graduacao_id_raw and str(graduacao_id_raw).isdigit()) else None
        # Turma e modalidade: só gestor/academy pode alterar; aluno/responsavel mantêm os atuais
        pode_alterar_turma_mod = current_user.has_role("admin") or current_user.has_role("gestor_academia")
        if pode_alterar_turma_mod:
            turmas_ids = [int(x) for x in form.getlist("turmas_ids") if x and str(x).isdigit()]
        else:
            turmas_ids = aluno.get("turmas_ids") or []
            if not turmas_ids and aluno.get("TurmaID"):
                turmas_ids = [aluno["TurmaID"]]
        TurmaID = turmas_ids[0] if turmas_ids else form.get("TurmaID") or None

        nacionalidade = _clean_str(form.get("nacionalidade"))
        nome_pai = _clean_str(form.get("nome_pai"))
        nome_mae = _clean_str(form.get("nome_mae"))

        cpf = normalizar_cpf(form.get("cpf"))
        rg = _clean_str(form.get("rg"))
        orgao_emissor = _clean_str(form.get("orgao_emissor"))
        rg_data_emissao = form.get("rg_data_emissao") or None

        cep = _clean_str(form.get("cep"))
        endereco = _clean_str(form.get("endereco"))  # rua
        numero = _clean_str(form.get("numero"))
        complemento = _clean_str(form.get("complemento"))
        bairro = _clean_str(form.get("bairro"))
        cidade = _clean_str(form.get("cidade"))
        estado = _clean_str(form.get("estado"))

        responsavel_nome = _clean_str(form.get("responsavel_nome"))
        responsavel_parentesco = _clean_str(
            form.get("responsavel_parentesco") or form.get("responsavel_grau_parentesco")
        )

        email = _clean_str(form.get("email"))
        telefone_celular = _clean_str(form.get("telefone_celular"))
        telefone_residencial = _clean_str(form.get("telefone_residencial"))
        telefone_comercial = _clean_str(form.get("telefone_comercial"))
        telefone_outro = _clean_str(form.get("telefone_outro"))

        peso_str = form.get("peso") or None
        peso = None
        if peso_str:
            peso = float(str(peso_str).replace(",", "."))

        ultimo_exame_faixa = form.get("ultimo_exame_faixa") or None

        zempo = _clean_str(form.get("zempo"))
        data_cadastro_zempo = form.get("data_cadastro_zempo") or None
        cadastro_zempo = form.get("cadastro_zempo") == "1"
        if not cadastro_zempo:
            zempo = None
            data_cadastro_zempo = None

        responsavel_financeiro_nome = _clean_str(form.get("responsavel_financeiro_nome"))
        responsavel_financeiro_cpf = normalizar_cpf(form.get("responsavel_financeiro_cpf"))
        responsavel_financeiro_telefone = _clean_str(form.get("responsavel_financeiro_telefone"))

        observacoes = _clean_str(form.get("observacoes"))

        # Campo ativo: se não informado, usa 1 (padrão da coluna não permite NULL)
        # A tela de edição não tem o campo: sem ele, mantém a situação atual
        # (antes salvar o cadastro de um inativo o reativava sem querer). Ativar
        # e inativar passam por alterar_status_aluno.
        ativo_val = form.get("ativo")
        if ativo_val in ("1", "on"):
            ativo = 1
        elif ativo_val in ("0", "off"):
            ativo = 0
        else:
            ativo = 1 if aluno.get("ativo") in (None, 1, True) or str(aluno.get("ativo")) == "1" else 0

        if pode_alterar_turma_mod:
            modalidades_ids_raw = request.form.getlist("aluno_modalidade_ids")
            id_acad = acad_form
            if id_acad:
                cursor.execute(
                    "SELECT modalidade_id FROM academia_modalidades WHERE academia_id = %s",
                    (id_acad,),
                )
                ids_validos = {r["modalidade_id"] for r in cursor.fetchall()}
                modalidades_ids = [str(x) for x in modalidades_ids_raw if str(x).strip().isdigit() and int(x) in ids_validos]
                # Academia de uma modalidade só: o aluno fica nela mesmo sem marcar.
                if not modalidades_ids and len(ids_validos) == 1:
                    modalidades_ids = [str(next(iter(ids_validos)))]
            else:
                modalidades_ids = [x for x in modalidades_ids_raw if str(x).strip()]
        else:
            modalidades_ids = [str(x) for x in (aluno.get("modalidades_ids") or [])]

        if graduacao_id:
            try:
                cursor.execute("SELECT modalidade_id FROM graduacao WHERE id = %s", (graduacao_id,))
                g_sel = cursor.fetchone()
                if not g_sel:
                    graduacao_id = None
                else:
                    mod_grad = g_sel.get("modalidade_id")
                    if mod_grad is not None and int(mod_grad) not in [int(x) for x in modalidades_ids]:
                        graduacao_id = None
            except Exception:
                pass

        # Faixa branca não tem data de graduação (o aluno começa nela). O JS
        # desliga o campo, mas quem decide é o servidor.
        faixa_branca = graduacao_eh_branca(cursor, graduacao_id)
        if faixa_branca:
            ultimo_exame_faixa = None

        # Foto
        foto_dataurl = form.get("foto")
        foto_arquivo = request.files.get("foto_arquivo")
        foto_atual = aluno.get("foto")

        foto_filename = foto_atual
        if foto_dataurl:
            foto_filename = salvar_imagem_base64(foto_dataurl, f"aluno_{aluno_id}")
        elif foto_arquivo:
            foto_filename = salvar_arquivo_upload(foto_arquivo, f"aluno_{aluno_id}")

        # Obrigatórios da academia do aluno. Na edição só trava (1) apagar um
        # campo obrigatório que já estava preenchido e (2) o que a edição já
        # exigia antes — nome, nascimento, e-mail e telefone do responsável
        # financeiro (número da cobrança online e do lembrete de WhatsApp) —
        # enquanto a academia os mantiver obrigatórios. Ficha antiga com outros
        # buracos continua salvando; a tela só avisa o que falta.
        faltando = campos_obrig.validar(
            form, aluno.get("id_academia"), anterior=aluno, faixa_branca=faixa_branca)
        if faltando:
            flash(
                "Não foi possível salvar. Preencha: " + ", ".join(faltando) + ".",
                "danger",
            )
            db.close()
            return redirect(
                url_for("alunos.editar_aluno", aluno_id=aluno_id,
                        next=request.args.get("next") or request.form.get("next") or "")
            )

        cursor.execute("SHOW COLUMNS FROM alunos")
        colunas_alunos = {row["Field"] for row in cursor.fetchall()}

        try:
            # Atualizar aluno
            cursor_update = db.cursor()
            cursor_update.execute(
                """
                UPDATE alunos SET
                    nome=%s,
                    data_nascimento=%s,
                    sexo=%s,
                    graduacao_id=%s,
                    peso=%s,
                    zempo=%s,
                    telefone=%s,
                    email=%s,
                    observacoes=%s,
                    ultimo_exame_faixa=%s,
                    TurmaID=%s,
                    cpf=%s,
                    nome_pai=%s,
                    nome_mae=%s,
                    responsavel_nome=%s,
                    responsavel_parentesco=%s,
                    nacionalidade=%s,
                    rg=%s,
                    orgao_emissor=%s,
                    rg_data_emissao=%s,
                    cep=%s,
                    rua=%s,
                    numero=%s,
                    complemento=%s,
                    bairro=%s,
                    cidade=%s,
                    estado=%s,
                    tel_residencial=%s,
                    tel_comercial=%s,
                    tel_celular=%s,
                    tel_outro=%s,
                    responsavel_financeiro_nome=%s,
                    responsavel_financeiro_cpf=%s,
                    responsavel_financeiro_telefone=%s,
                    foto=%s,
                    ativo=%s
                WHERE id=%s
                """,
                (
                    nome,
                    data_nascimento,
                    sexo,
                    graduacao_id,
                    peso,
                    zempo,
                    telefone_celular,
                    email,
                    observacoes,
                    ultimo_exame_faixa,
                    TurmaID,
                    cpf,
                    nome_pai,
                    nome_mae,
                    responsavel_nome,
                    responsavel_parentesco,
                    nacionalidade,
                    rg,
                    orgao_emissor,
                    rg_data_emissao,
                    cep,
                    endereco,
                    numero,
                    complemento,
                    bairro,
                    cidade,
                    estado,
                    telefone_residencial,
                    telefone_comercial,
                    telefone_celular,
                    telefone_outro,
                    responsavel_financeiro_nome,
                    responsavel_financeiro_cpf,
                    responsavel_financeiro_telefone,
                    foto_filename,
                    ativo,
                    aluno_id,
                ),
            )

            if "data_cadastro_zempo" in colunas_alunos:
                cursor_update.execute(
                    "UPDATE alunos SET data_cadastro_zempo=%s WHERE id=%s",
                    (data_cadastro_zempo, aluno_id),
                )

            # Sincronizar foto com o usuário vinculado (se houver)
            if foto_filename and foto_filename != foto_atual:
                try:
                    cursor_update.execute(
                        "UPDATE usuarios u "
                        "JOIN alunos a ON a.usuario_id = u.id "
                        "SET u.foto = %s "
                        "WHERE a.id = %s AND a.usuario_id IS NOT NULL",
                        (foto_filename, aluno_id),
                    )
                except Exception:
                    pass

            # Atualizar modalidades N:N sem apagar o vínculo das que ficam: é nele
            # que mora a faixa de cada modalidade.
            _cd = db.cursor(dictionary=True)   # mesma conexão, mesma transação
            # Só remove modalidades que esta tela oferecia (as de outra academia ficam).
            grad_mod.sincronizar_modalidades(_cd, aluno_id, modalidades_ids,
                                             escopo={m["id"] for m in (modalidades or [])})
            grad_mod.gravar_faixas(_cd, aluno_id, _faixas_do_form(request.form, modalidades_ids),
                                   _datas_do_form(request.form, modalidades_ids))
            _cd.close()

            # Atualizar aluno_turmas N:N (múltiplas turmas). Só mexe nas turmas que
            # esta tela oferecia: as de outra academia (que o usuário nem vê) ficam.
            try:
                _ofertadas = [t["TurmaID"] for t in (turmas or []) if t.get("TurmaID")]
                if _ofertadas:
                    _ph = ",".join(["%s"] * len(_ofertadas))
                    cursor_update.execute(
                        f"DELETE FROM aluno_turmas WHERE aluno_id = %s AND TurmaID IN ({_ph})",
                        (aluno_id, *_ofertadas),
                    )
                for tid in turmas_ids:
                    if tid:
                        cursor_update.execute(
                            "INSERT IGNORE INTO aluno_turmas (aluno_id, TurmaID) VALUES (%s, %s)",
                            (aluno_id, tid),
                        )
            except Exception:
                pass

            db.commit()
            flash(f'Dados do aluno "{nome}" atualizados com sucesso!', "success")
            db.close()
            redirect_url = request.form.get("next") or back_url
            return redirect(redirect_url)

        except Exception as e:
            db.rollback()
            msg = str(e)
            if "Duplicate entry" in msg and (
                "responsavel_financeiro" in msg.lower() or "financeiro_cpf" in msg.lower()
            ):
                flash(
                    "O banco ainda impede repetir o CPF do responsável financeiro. "
                    "Execute: .venv/bin/python migrations/executar_drop_unique_responsavel_financeiro_cpf.py",
                    "danger",
                )
            elif "Duplicate entry" in msg and "unq_cpf" in msg:
                flash(
                    "CPF do aluno já está cadastrado para outro aluno.",
                    "danger",
                )
            else:
                flash(f"Erro ao atualizar aluno: {e}", "danger")

    # Para aluno/responsável: exibir turmas e modalidades em texto (somente leitura)
    turmas_ids = aluno.get("turmas_ids") or []
    if not turmas_ids and aluno.get("TurmaID"):
        turmas_ids = [aluno["TurmaID"]]
    turmas_display = ", ".join(
        t.get("Nome", "") or "" for t in turmas if t.get("TurmaID") in turmas_ids
    ) if turmas else "—"
    modalidades_ids = aluno.get("modalidades_ids") or []
    modalidades_display = ", ".join(
        m.get("nome", "") or "" for m in modalidades if m.get("id") in modalidades_ids
    ) if modalidades else "—"

    # Vínculos com outras academias (a principal vem marcada).
    from utils.alunos_academias import academias_do_aluno, academias_disponiveis_para_vinculo
    cur_v = db.cursor(dictionary=True, buffered=True)
    try:
        academias_vinculadas = academias_do_aluno(cur_v, aluno_id)
        academias_para_vincular = academias_disponiveis_para_vinculo(cur_v, aluno_id)
    finally:
        cur_v.close()

    pode_vincular_academia = (
        current_user.has_role("admin") or current_user.has_role("gestor_associacao")
        or current_user.has_role("gestor_academia")
    )

    # Faixa de cada modalidade do aluno, para os seletores "Faixa — <modalidade>".
    _cf = db.cursor(dictionary=True)
    _fxs = grad_mod.faixas_por_modalidade(_cf, [aluno_id]).get(aluno_id, [])
    faixas_atuais = {f["modalidade_id"]: f["graduacao_id"] for f in _fxs}
    datas_atuais = {f["modalidade_id"]: f.get("data_graduacao") for f in _fxs}
    _cf.close()
    db.close()
    # Campo sem informação (ex.: aluno vindo do pré-cadastro) aparece vazio, não
    # "None". O peso fica de fora: o template trata a ausência dele à parte.
    aluno = {k: ("" if v is None and k != "peso" else v) for k, v in aluno.items()}
    return render_template(
        "alunos/editar_aluno.html",
        aluno=aluno, faixas_atuais=faixas_atuais, datas_atuais=datas_atuais,
        graduacoes=graduacoes,
        turmas=turmas,
        modalidades=modalidades,
        turmas_display=turmas_display,
        modalidades_display=modalidades_display,
        academias_vinculadas=academias_vinculadas,
        academias_para_vincular=academias_para_vincular,
        pode_vincular_academia=pode_vincular_academia,
        # Avisa o que falta no cadastro antigo — sem travar o salvamento, senão
        # nem uma correção de telefone passaria antes de completar tudo.
        campos_pendentes=campos_pendentes_do_aluno(aluno),
        # `required` do HTML: o mesmo critério que o servidor aplica no POST.
        obrigatorios=campos_obrig.exigidos(aluno.get("id_academia"), anterior=aluno),
        back_url=back_url,
    )


# ======================================================
# 🔹 4. EXCLUIR ALUNO
# ======================================================

@bp_alunos.route("/excluir_aluno/<int:aluno_id>", methods=["POST"])
@login_required
def excluir_aluno(aluno_id):
    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    cursor.execute(
        "SELECT id, nome, id_academia FROM alunos WHERE id = %s", (aluno_id,)
    )
    aluno = cursor.fetchone()

    if not aluno:
        flash("Aluno não encontrado.", "danger")
        db.close()
        return redirect(url_for("alunos.lista_alunos"))

    _gestor_acad = _academia_do_gestor()
    _eh_principal = aluno["id_academia"] == _gestor_acad
    # O gestor pode excluir se o aluno é da sua academia — principal OU vínculo.
    pode_excluir = current_user.has_role("admin") or (
        current_user.has_role("gestor_academia")
        and aluno_vinculado_a_academia(cursor, aluno_id, _gestor_acad)
    )

    if not pode_excluir:
        flash("Você não tem permissão para excluir este aluno.", "danger")
        db.close()
        return redirect(url_for("alunos.lista_alunos"))

    # Aluno compartilhado entre academias: quando quem exclui é o gestor de uma
    # academia VINCULADA (não a principal), não apagamos o cadastro — apenas
    # removemos o vínculo, preservando o aluno para a academia principal. A exclusão
    # total do cadastro fica restrita ao admin ou à academia principal do aluno.
    if (
        not current_user.has_role("admin")
        and current_user.has_role("gestor_academia")
        and not _eh_principal
    ):
        try:
            from utils.alunos_academias import desvincular
            ok, msg = desvincular(cursor, aluno_id, _gestor_acad)
            db.commit()
            flash(
                msg if ok else (msg or "Não foi possível remover o vínculo."),
                "success" if ok else "warning",
            )
        except Exception as e:
            db.rollback()
            flash(f"Erro ao remover vínculo do aluno: {e}", "danger")
        db.close()
        return redirect(url_for("alunos.lista_alunos"))

    try:
        # aluno_modalidades tem ON DELETE CASCADE, mas não custa garantir:
        cursor.execute("DELETE FROM aluno_modalidades WHERE aluno_id = %s", (aluno_id,))
        cursor.execute("DELETE FROM alunos WHERE id = %s", (aluno_id,))
        db.commit()
        flash(f'Aluno "{aluno["nome"]}" excluído com sucesso!', "success")
    except Exception as e:
        db.rollback()
        flash(f"Erro ao excluir aluno: {e}", "danger")

    db.close()
    return redirect(url_for("alunos.lista_alunos"))


# ======================================================
# 🔹 MATRÍCULA DO ALUNO — passo seguinte à promoção do pré-cadastro
# ======================================================
# Promover criava o aluno e devolvia o gestor para a lista de pré-cadastros,
# de onde ele tinha que caçar o aluno novo para dizer em que turma ele entra,
# que modalidade treina e qual mensalidade cobrar. Agora a promoção emenda
# nesta tela, que resolve os três de uma vez. Ela também serve sozinha, para
# qualquer aluno que ficou sem turma.

_DIAS_POR_MES = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30,
                 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}

MESES_MATRICULA = [
    (1, "Janeiro"), (2, "Fevereiro"), (3, "Março"), (4, "Abril"),
    (5, "Maio"), (6, "Junho"), (7, "Julho"), (8, "Agosto"),
    (9, "Setembro"), (10, "Outubro"), (11, "Novembro"), (12, "Dezembro"),
]


# =====================================================
# 🔹 Vínculo do aluno com mais de uma academia
# =====================================================
# `alunos.id_academia` segue sendo a principal (e o que conta nos relatórios);
# estas rotas cuidam apenas dos vínculos adicionais.


# Rotas de rotas_lista.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de alunos.py.
from .rotas_lista import (  # noqa: E402,F401
    _agrupar_abertos_por_plano, _carregar_ctx_modal, _categorias_do_aluno,
    _formatar_data_pg_br, _freq_judo, _mensalidade_quitada_por_desconto_integral,
    _montar_contexto_lista, _receitas_linhas_por_mensalidade_ids,
    enriquecer_aluno_para_modal, extrair_numero, lista_alunos, modais_aluno,
    pagamento_detalhes_mensalidade, parse_carencia, parse_date,
)


# Rotas de rotas_matricula.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de alunos.py.
from .rotas_matricula import (  # noqa: E402,F401
    _idade_anos_completa, _permite_modal_matricula_turma, _turmas_para_matricula,
    _voltar_da_matricula, matricula_inicial, matricular_turma_post,
    transferir_aluno_academia_associacao, turmas_matricula_json,
)


# Rotas de rotas_situacao.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de alunos.py.
from .rotas_situacao import (  # noqa: E402,F401
    _corte_cancelamento, _extra_da_mensagem, _pode_falar_com_aluno, _pode_gerir_vinculos,
    academias_do_aluno_view, alterar_status_aluno, desistencia_dados, desvincular_academia,
    historico_aulas, mensagem_enviar, mensagem_previa, registrar_desistencia,
    tornar_principal_academia, vincular_academia,
)
