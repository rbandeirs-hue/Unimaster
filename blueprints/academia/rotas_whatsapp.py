"""WhatsApp da academia: conexão, configuração, avisos e mensagens.
Mesmo blueprint da academia."""
from flask import render_template, redirect, url_for, flash, session, request, jsonify
from flask_login import login_required, current_user
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _get_academia_gerenciamento, academia_bp,
)


# =====================================================================
# 📱 WHATSAPP (Baileys) — conexão por academia + automações
# =====================================================================
def _wpp_papel_ok():
    return (
        current_user.has_role("gestor_academia")
        or current_user.has_role("admin")
        or current_user.has_role("gestor_federacao")
        or current_user.has_role("gestor_associacao")
    )


@academia_bp.route("/whatsapp")
@login_required
def whatsapp_config():
    if not _wpp_papel_ok():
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
        "SELECT id, nome, whatsapp_numero, whatsapp_lembrete_mensalidade, whatsapp_avisos, "
        "COALESCE(whatsapp_aniversario, 0) AS whatsapp_aniversario, whatsapp_conectado_em "
        "FROM academias WHERE id = %s",
        (academia_id,),
    )
    acad = cur.fetchone() or {}
    cur.close(); conn.close()

    from utils import whatsapp as wpp
    from utils import whatsapp_log as wlog
    st = wpp.status(academia_id)

    # Estatísticas reais (log de envios) + estado das automações.
    from datetime import date as _date
    _meses_pt = ["", "janeiro", "fevereiro", "março", "abril", "maio", "junho",
                 "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
    _hoje = _date.today()
    mes_label = f"{_meses_pt[_hoje.month]} de {_hoje.year}"
    stats = wlog.resumo_mes(academia_id)
    automacoes_ativas = sum(1 for k in (
        "whatsapp_lembrete_mensalidade", "whatsapp_avisos", "whatsapp_aniversario"
    ) if acad.get(k))
    ultimos = wlog.ultimos_lotes(academia_id, limite=6)
    ultimo_tipo = wlog.ultimo_por_tipo(academia_id)

    # Modelos ativos — alimentam o seletor da mensagem de teste.
    from utils import whatsapp_templates as tpl
    try:
        _dados = tpl.carregar(academia_id)
        modelos = [{"tipo": t, "label": tpl.TIPOS[t]["label"], "ativo": _dados[t]["ativo"]}
                   for t in tpl.ORDEM]
    except Exception:
        modelos = []

    return render_template(
        "academia/whatsapp.html",
        modelos=modelos,
        academia_id=academia_id, academias=academias, acad=acad,
        academia={"id": academia_id, "nome": acad.get("nome")},
        wpp_status=st.get("status", "offline"), wpp_numero=st.get("number"),
        servico_online=wpp.disponivel(),
        stats=stats, automacoes_ativas=automacoes_ativas,
        ultimos_envios=ultimos, ultimo_por_tipo=ultimo_tipo,
        conectado_em=acad.get("whatsapp_conectado_em"), mes_label=mes_label,
    )


@academia_bp.route("/whatsapp/conectar", methods=["POST"])
@login_required
def whatsapp_conectar():
    if not _wpp_papel_ok():
        return jsonify({"erro": "negado"}), 403
    academia_id, _ = _get_academia_gerenciamento()
    from utils import whatsapp as wpp
    return jsonify(wpp.conectar(academia_id))


@academia_bp.route("/whatsapp/qr")
@login_required
def whatsapp_qr():
    if not _wpp_papel_ok():
        return jsonify({"erro": "negado"}), 403
    academia_id, _ = _get_academia_gerenciamento()
    from utils import whatsapp as wpp
    info = wpp.qrcode(academia_id)
    # ao conectar, guarda o número para exibição
    if info.get("status") == "open" and info.get("number"):
        try:
            conn = get_db_connection(); cur = conn.cursor()
            # Marca o início da sessão só na transição desconectado→conectado,
            # para "Sessão ativa desde" não reiniciar a cada poll do QR.
            cur.execute(
                "UPDATE academias SET whatsapp_numero=%s, "
                "whatsapp_conectado_em=COALESCE(whatsapp_conectado_em, NOW()) WHERE id=%s",
                (info["number"], academia_id),
            )
            conn.commit(); cur.close(); conn.close()
        except Exception:
            pass
    return jsonify(info)


@academia_bp.route("/whatsapp/desconectar", methods=["POST"])
@login_required
def whatsapp_desconectar():
    if not _wpp_papel_ok():
        return jsonify({"erro": "negado"}), 403
    academia_id, _ = _get_academia_gerenciamento()
    from utils import whatsapp as wpp
    r = wpp.logout(academia_id)
    try:
        conn = get_db_connection(); cur = conn.cursor()
        cur.execute("UPDATE academias SET whatsapp_numero=NULL, whatsapp_conectado_em=NULL WHERE id=%s", (academia_id,))
        conn.commit(); cur.close(); conn.close()
    except Exception:
        pass
    return jsonify(r)


@academia_bp.route("/whatsapp/configurar", methods=["POST"])
@login_required
def whatsapp_configurar():
    if not _wpp_papel_ok():
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    academia_id, _ = _get_academia_gerenciamento()
    lembrete = 1 if request.form.get("whatsapp_lembrete_mensalidade") == "1" else 0
    avisos = 1 if request.form.get("whatsapp_avisos") == "1" else 0
    aniversario = 1 if request.form.get("whatsapp_aniversario") == "1" else 0
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute(
        "UPDATE academias SET whatsapp_lembrete_mensalidade=%s, whatsapp_avisos=%s, "
        "whatsapp_aniversario=%s WHERE id=%s",
        (lembrete, avisos, aniversario, academia_id),
    )
    conn.commit(); cur.close(); conn.close()
    flash("Preferências de WhatsApp salvas.", "success")
    return redirect(url_for("academia.whatsapp_config", academia_id=academia_id))


@academia_bp.route("/whatsapp/teste", methods=["POST"])
@login_required
def whatsapp_teste():
    if not _wpp_papel_ok():
        return jsonify({"erro": "negado"}), 403
    academia_id, _ = _get_academia_gerenciamento()
    telefone = (request.form.get("telefone") or "").strip()
    if not telefone:
        return jsonify({"ok": False, "erro": "informe um telefone"}), 400
    from utils import whatsapp as wpp
    from utils import whatsapp_log as wlog
    # Modelo escolhido no seletor: envia o texto real do modelo com dados de
    # exemplo. Sem modelo, manda a mensagem de teste padrão.
    modelo = (request.form.get("modelo") or "").strip()
    mensagem = "✅ Teste do Unimaster: seu WhatsApp está conectado e pronto para enviar mensagens automáticas."
    if modelo:
        try:
            from utils import whatsapp_templates as tpl
            if modelo in tpl.TIPOS:
                texto, _ativo = tpl.obter(academia_id, modelo)
                ctx = {
                    "nome": "Ana", "aluno": "Ana Beatriz Sousa",
                    "valor": "R$ 70,00", "vencimento": "10/09/2026",
                    "link": "pesv.org.br/pag/8f2c", "pix": "",
                    "academia": "", "mes": "09/2026",
                }
                mensagem = "🧪 (teste) " + tpl.render(texto, ctx)
        except Exception:
            pass
    ok, info = wpp.enviar(academia_id, telefone, mensagem)
    wlog.registrar(academia_id, "teste", "entregue" if ok else "falha", telefone=telefone,
                   erro=(info or {}).get("erro") if isinstance(info, dict) else None)
    return jsonify({"ok": ok, "info": info})


def _avisos_ligados(academia_id):
    """A academia autorizou o envio de avisos em massa?

    Na dúvida, False: é uma mensagem que sai para dezenas de pessoas de uma
    vez, e o erro de mandar sem querer não tem desfazer.
    """
    if not academia_id:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COALESCE(whatsapp_avisos, 0) FROM academias WHERE id = %s",
                    (academia_id,))
        r = cur.fetchone()
        return bool(r and r[0])
    except Exception:
        return False
    finally:
        cur.close()
        conn.close()


@academia_bp.route("/whatsapp/avisos")
@login_required
def whatsapp_avisos():
    if not _wpp_papel_ok():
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
        """SELECT id, nome, tel_celular, telefone, responsavel_financeiro_telefone
           FROM alunos WHERE id_academia = %s AND ativo = 1 ORDER BY nome""",
        (academia_id,),
    )
    alunos_raw = cur.fetchall()

    def _tem_tel(a):
        return bool((a.get("responsavel_financeiro_telefone") or a.get("tel_celular") or a.get("telefone") or "").strip())

    # Lista enxuta para o seletor "Selecionar alunos" e para o cálculo de resumo.
    alunos = [{"id": a["id"], "nome": a["nome"], "tem_tel": _tem_tel(a)} for a in alunos_raw]
    total_alunos = len(alunos)
    total_sem_tel = sum(0 if a["tem_tel"] else 1 for a in alunos)

    # Turmas com contagem de alunos e quantos sem telefone (para o resumo por turma).
    cur.execute("SELECT TurmaID AS id, Nome AS nome FROM turmas WHERE id_academia = %s ORDER BY Nome", (academia_id,))
    turmas_raw = cur.fetchall()
    # Mapa aluno_id -> tem_tel para contar por turma sem nova consulta pesada.
    tem_tel_por_aluno = {a["id"]: a["tem_tel"] for a in alunos}
    turmas = []
    for t in turmas_raw:
        cur.execute("SELECT aluno_id FROM aluno_turmas WHERE TurmaID = %s", (t["id"],))
        ids_t = [r["aluno_id"] for r in cur.fetchall() if r["aluno_id"] in tem_tel_por_aluno]
        turmas.append({
            "id": t["id"], "nome": t["nome"],
            "total": len(ids_t),
            "sem_tel": sum(0 if tem_tel_por_aluno.get(i) else 1 for i in ids_t),
        })
    cur.close(); conn.close()

    from utils import whatsapp as wpp
    from utils import whatsapp_templates as tpl
    st = wpp.status(academia_id)
    try:
        _dm = tpl.carregar(academia_id)
        modelos = [{"tipo": t, "label": tpl.TIPOS[t]["label"], "texto": _dm[t]["texto"]} for t in tpl.ORDEM]
    except Exception:
        modelos = []
    nome_acad = next((a.get("nome") for a in (academias or []) if a.get("id") == academia_id), None)
    return render_template(
        "academia/whatsapp_avisos.html",
        academia_id=academia_id, academias=academias,
        academia={"id": academia_id, "nome": nome_acad},
        alunos=alunos, turmas=turmas, modelos=modelos,
        total_alunos=total_alunos, total_sem_tel=total_sem_tel,
        conectado=(st.get("status") == "open"),
        avisos_ligados=_avisos_ligados(academia_id),
    )


@academia_bp.route("/whatsapp/avisos/enviar", methods=["POST"])
@login_required
def whatsapp_avisos_enviar():
    if not _wpp_papel_ok():
        return jsonify({"ok": False, "erro": "negado"}), 403
    academia_id, _ = _get_academia_gerenciamento()
    mensagem = (request.form.get("mensagem") or "").strip()
    destino = (request.form.get("destino") or "todos").strip()
    if not mensagem:
        return jsonify({"ok": False, "erro": "Escreva a mensagem."}), 400

    # O interruptor "Avisos gerais" da tela de WhatsApp existia e não era
    # consultado em lugar nenhum: desligado, o sistema continuava disparando.
    # A trava é aqui, no servidor — esconder o botão não basta, a chamada é
    # um POST que qualquer um pode repetir.
    if not _avisos_ligados(academia_id):
        return jsonify({
            "ok": False,
            "erro": ("Os avisos gerais estão desligados para esta academia. "
                     "Ligue em WhatsApp › Avisos gerais para poder enviar."),
        }), 409

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    turma_nome = ""
    base = ("SELECT a.id, a.nome, a.tel_celular, a.telefone, a.responsavel_financeiro_telefone "
            "FROM alunos a WHERE a.id_academia = %s AND a.ativo = 1")
    params = [academia_id]
    if destino == "turma":
        turma_id = request.form.get("turma_id", type=int)
        if not turma_id:
            cur.close(); conn.close()
            return jsonify({"ok": False, "erro": "Selecione a turma."}), 400
        base += " AND a.id IN (SELECT aluno_id FROM aluno_turmas WHERE TurmaID = %s)"
        params.append(turma_id)
        try:
            cur.execute("SELECT Nome FROM turmas WHERE TurmaID = %s", (turma_id,))
            turma_nome = ((cur.fetchone() or {}).get("Nome") or "").strip()
        except Exception:
            turma_nome = ""
    elif destino == "selecionados":
        ids = request.form.getlist("aluno_ids")
        ids = [int(i) for i in ids if str(i).isdigit()]
        if not ids:
            cur.close(); conn.close()
            return jsonify({"ok": False, "erro": "Selecione ao menos um aluno."}), 400
        base += " AND a.id IN (%s)" % ",".join(["%s"] * len(ids))
        params.extend(ids)
    cur.execute(base + " ORDER BY a.nome", tuple(params))
    alunos = cur.fetchall()
    # Nome da academia para o placeholder {academia}.
    cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
    nome_acad = ((cur.fetchone() or {}).get("nome") or "").strip()
    cur.close(); conn.close()

    from utils import whatsapp as wpp
    from utils import whatsapp_log as wlog
    import uuid
    lote_id = "aviso-" + uuid.uuid4().hex[:12]
    enviados = falhas = sem_tel = 0
    for a in alunos:
        tel = (a.get("responsavel_financeiro_telefone") or a.get("tel_celular") or a.get("telefone") or "").strip()
        if not tel:
            sem_tel += 1
            wlog.registrar(academia_id, "aviso", "sem_numero", aluno_id=a.get("id"), lote_id=lote_id)
            continue
        # Substitui as variáveis suportadas nos avisos.
        primeiro = (a.get("nome") or "").split(" ")[0]
        texto = (mensagem
                 .replace("{nome}", primeiro)
                 .replace("{aluno}", a.get("nome") or "")
                 .replace("{turma}", turma_nome)
                 .replace("{academia}", nome_acad))
        ok, info = wpp.enviar(academia_id, tel, texto)
        if ok:
            enviados += 1
            wlog.registrar(academia_id, "aviso", "entregue", aluno_id=a.get("id"), telefone=tel, lote_id=lote_id)
        else:
            falhas += 1
            wlog.registrar(academia_id, "aviso", "falha", aluno_id=a.get("id"), telefone=tel,
                           erro=(info or {}).get("erro") if isinstance(info, dict) else None, lote_id=lote_id)
    return jsonify({"ok": True, "resumo": {"enviados": enviados, "falhas": falhas, "sem_telefone": sem_tel, "total": len(alunos)}})


@academia_bp.route("/whatsapp/mensagens", methods=["GET", "POST"])
@login_required
def whatsapp_mensagens():
    if not _wpp_papel_ok():
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    session["modo_painel"] = "academia"
    session["academia_gerenciamento_id"] = academia_id

    from utils import whatsapp_templates as tpl
    if request.method == "POST":
        for tipo in tpl.TIPOS:
            texto = (request.form.get("texto_" + tipo) or "").strip()
            ativo = request.form.get("ativo_" + tipo) == "1"
            if not texto:
                texto = tpl.padrao(tipo)
            tpl.salvar(academia_id, tipo, texto, ativo)
        flash("Mensagens salvas.", "success")
        return redirect(url_for("academia.whatsapp_mensagens", academia_id=academia_id))

    dados = tpl.carregar(academia_id)
    itens = [{"tipo": t, "label": tpl.TIPOS[t]["label"],
              "texto": dados[t]["texto"], "ativo": dados[t]["ativo"],
              "padrao": tpl.TIPOS[t]["default"]} for t in tpl.ORDEM]
    nome_acad = next((a.get("nome") for a in (academias or []) if a.get("id") == academia_id), None)
    from datetime import date as _date
    _meses_pt = ["", "janeiro", "fevereiro", "março", "abril", "maio", "junho",
                 "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
    return render_template(
        "academia/whatsapp_mensagens.html",
        academia_id=academia_id, academias=academias,
        academia={"id": academia_id, "nome": nome_acad}, itens=itens,
        mes_exemplo=_meses_pt[_date.today().month],
    )
