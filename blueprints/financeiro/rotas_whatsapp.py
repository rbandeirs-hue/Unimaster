"""Lembretes e confirmações de cobrança por WhatsApp. Mesmo blueprint do financeiro."""
from flask import request, jsonify
from flask_login import login_required
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _get_academia_id, bp_financeiro,
)


@bp_financeiro.route("/mensalidades/<int:ma_id>/lembrete-whatsapp", methods=["POST"])
@login_required
def lembrete_whatsapp_individual(ma_id):
    """Envia o lembrete de uma mensalidade pelo WhatsApp da academia."""
    academia_id = _get_academia_id()
    if not academia_id:
        return jsonify({"ok": False, "erro": "academia não definida"}), 400
    from utils import whatsapp_lembretes as lem
    ok, msg = lem.enviar_um(academia_id, ma_id)
    return jsonify({"ok": ok, "msg": msg})


def _confirmacao_whatsapp(tipo, registro_id):
    """Reenvia a confirmação de pagamento pelo WhatsApp (botão da lista).

    Só para registro desta academia e já pago — a confirmação diz "recebemos
    o seu pagamento". Usa o mesmo modelo e o mesmo envio da baixa automática.
    """
    academia_id = _get_academia_id()
    if not academia_id:
        return jsonify({"ok": False, "erro": "academia não definida"}), 400
    tabela = "cobranca_avulsa" if tipo == "cobranca_avulsa" else "mensalidade_aluno"
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            f"""SELECT r.status, a.id_academia FROM {tabela} r
                JOIN alunos a ON a.id = r.aluno_id WHERE r.id = %s""", (registro_id,))
        r = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    if not r or int(r["id_academia"] or 0) != int(academia_id):
        return jsonify({"ok": False, "msg": "Cobrança não encontrada nesta academia."}), 404
    if r["status"] != "pago":
        return jsonify({"ok": False, "msg": "Só dá para enviar a confirmação de uma cobrança paga."}), 400
    from utils import whatsapp_lembretes as lem
    ok = lem.enviar_confirmacao_pagamento(registro_id, tipo=tabela)
    return jsonify({"ok": ok, "msg": "Confirmação enviada." if ok else
                    "Não foi possível enviar. Confira se o WhatsApp da academia está conectado, "
                    "se o modelo de confirmação de pagamento está ativo e se o aluno tem telefone."})


@bp_financeiro.route("/mensalidades/<int:ma_id>/confirmacao-whatsapp", methods=["POST"])
@login_required
def confirmacao_whatsapp_mensalidade(ma_id):
    return _confirmacao_whatsapp("mensalidade_aluno", ma_id)


@bp_financeiro.route("/cobranca-avulsa/<int:av_id>/confirmacao-whatsapp", methods=["POST"])
@login_required
def confirmacao_whatsapp_avulsa(av_id):
    return _confirmacao_whatsapp("cobranca_avulsa", av_id)


@bp_financeiro.route("/cobranca-avulsa/<int:av_id>/lembrete-whatsapp", methods=["POST"])
@login_required
def lembrete_whatsapp_avulsa(av_id):
    """Envia o lembrete de uma cobrança avulsa pelo WhatsApp da academia.

    Igual ao da mensalidade: mesmo canal, link de pagamento emitido se faltar,
    e o modelo "Lembrete de cobrança avulsa", que diz o que está sendo cobrado.
    """
    academia_id = _get_academia_id()
    if not academia_id:
        return jsonify({"ok": False, "erro": "academia não definida"}), 400
    from utils import whatsapp_lembretes as lem
    ok, msg = lem.enviar_um_avulsa(academia_id, av_id)
    return jsonify({"ok": ok, "msg": msg})


@bp_financeiro.route("/mensalidades/lembretes-whatsapp", methods=["POST"])
@login_required
def lembretes_whatsapp_lote():
    """Envia lembretes em lote para mensalidades pendentes/atrasadas da academia."""
    academia_id = _get_academia_id()
    if not academia_id:
        return jsonify({"ok": False, "erro": "academia não definida"}), 400
    try:
        dias = int(request.form.get("dias", 3))
    except (TypeError, ValueError):
        dias = 3
    # Recorte por aluno: quando a tela está filtrada numa pessoa, o botão fala
    # só com ela. Sem isto, abrir a mensalidade de um aluno e clicar em
    # "Lembretes" cobrava a academia inteira.
    aluno_id = request.form.get("aluno_id", type=int)
    if aluno_id:
        db = get_db_connection()
        cur = db.cursor()
        try:
            cur.execute("SELECT 1 FROM alunos WHERE id = %s AND id_academia = %s",
                        (aluno_id, academia_id))
            if not cur.fetchone():
                return jsonify({"ok": False, "erro": "aluno não é desta academia"}), 403
        finally:
            cur.close()
            db.close()
    from utils import whatsapp_lembretes as lem
    # botão manual ignora o toggle (envia mesmo se a automação diária estiver off)
    resumo = lem.enviar_lote(academia_id, dias_antes=dias, somente_ativadas=False,
                             aluno_id=aluno_id, incluir_avulsas=True)
    resumo["aluno_id"] = aluno_id
    return jsonify({"ok": True, "resumo": resumo})
