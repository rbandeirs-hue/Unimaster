"""Assinatura do sistema — telas do administrador e da academia.

Regras e cálculo ficam em utils/saas.py; a baixa automática entra pelo webhook
e pelo retorno da InfinitePay em blueprints/financeiro/routes.py (origem "saas").
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from config import get_db_connection
from utils import saas
from utils.permissoes import somente_admin

bp_saas = Blueprint("saas", __name__)


def _db():
    conn = get_db_connection()
    return conn, conn.cursor(dictionary=True)


def _valor(txt):
    try:
        v = Decimal(str(txt or "0").replace(".", "").replace(",", ".") if "," in str(txt or "") else str(txt or "0"))
        return v if v >= 0 else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


def _contas(cur):
    """Academias que podem receber (têm algum meio configurado) e seus meios."""
    from blueprints.financeiro.routes import _gateway_config_academia, saas_gateway_configurado
    cur.execute("SELECT id, nome FROM academias ORDER BY nome")
    contas = []
    for a in cur.fetchall():
        cfg = _gateway_config_academia(a["id"]) or {}
        meios = saas.meios_da_conta(cfg, saas_gateway_configurado)
        if meios:
            contas.append(dict(a, meios=meios, ativo=(cfg.get("gateway_pagamento") or "").lower()))
    return contas


# ------------------------------------------------------------------ admin

@bp_saas.route("/sistema/assinaturas", methods=["GET", "POST"])
@login_required
@somente_admin
def admin_lista():
    conn, cur = _db()
    try:
        if request.method == "POST":
            acao = request.form.get("acao")
            if acao == "config":
                cur.execute(
                    """UPDATE saas_config SET academia_recebedora_id = %s, dia_vencimento = %s,
                              dias_aviso = %s WHERE id = 1""",
                    (request.form.get("academia_recebedora_id", type=int),
                     max(1, min(28, request.form.get("dia_vencimento", type=int) or 10)),
                     max(0, min(30, request.form.get("dias_aviso", type=int) or 5))))
                flash("Configuração da cobrança salva.", "success")
            elif acao == "assinatura":
                aid = request.form.get("academia_id", type=int)
                ativo = 1 if request.form.get("ativo") else 0
                valor = _valor(request.form.get("valor"))
                inicio = request.form.get("inicio") or None
                cur.execute("SELECT ativo FROM saas_assinatura WHERE academia_id = %s", (aid,))
                antes = cur.fetchone()
                cur.execute(
                    """INSERT INTO saas_assinatura (academia_id, valor, ativo, inicio)
                       VALUES (%s, %s, %s, COALESCE(%s, CURDATE()))
                       ON DUPLICATE KEY UPDATE valor = VALUES(valor), ativo = VALUES(ativo),
                                               inicio = COALESCE(%s, inicio, CURDATE())""",
                    (aid, valor, ativo, inicio, inicio))
                # Valor novo vale para o que ainda está em aberto e não venceu.
                cur.execute("""UPDATE saas_fatura SET valor = %s
                               WHERE academia_id = %s AND status = 'pendente' AND vencimento >= CURDATE()""",
                            (valor, aid))
                msg = "Assinatura salva."
                if antes and antes.get("ativo") and not ativo:
                    n = saas.cancelar_futuras(cur, aid)
                    if n:
                        msg += f" {n} fatura(s) futura(s) cancelada(s)."
                flash(msg, "success")
            conn.commit()
            return redirect(url_for("saas.admin_lista"))

        saas.garantir_faturas(cur)
        conn.commit()
        cfg = saas.config(cur)
        cur.execute("""SELECT id, nome, infinitepay_handle FROM academias ORDER BY nome""")
        academias = cur.fetchall()
        cur.execute("SELECT * FROM saas_assinatura")
        assin = {r["academia_id"]: r for r in cur.fetchall()}
        hoje = date.today()
        cur.execute(
            """SELECT academia_id,
                      MIN(CASE WHEN status='pendente' THEN vencimento END) AS proximo,
                      SUM(status='pendente' AND vencimento < %s) AS atrasadas,
                      MAX(CASE WHEN status='pago' THEN pago_em END) AS ultimo_pagamento,
                      SUM(status='pendente' AND comprovante_url IS NOT NULL) AS comprovantes
               FROM saas_fatura GROUP BY academia_id""", (hoje,))
        situ = {r["academia_id"]: r for r in cur.fetchall()}
        linhas = []
        for a in academias:
            s = assin.get(a["id"]) or {}
            linhas.append(dict(a, valor=s.get("valor"), ativo=bool(s.get("ativo")), inicio=s.get("inicio"),
                               **{k: (situ.get(a["id"]) or {}).get(k)
                                  for k in ("proximo", "atrasadas", "ultimo_pagamento", "comprovantes")}))
        linhas.sort(key=lambda l: (not l["ativo"], l["nome"]))
        contas = _contas(cur)
        nome_conta = {c["id"]: c["nome"] for c in contas}
        for l in linhas:
            s_ = assin.get(l["id"]) or {}
            l["conta"] = nome_conta.get(s_.get("academia_recebedora_id") or cfg.get("academia_recebedora_id"))
            l["meio"] = saas.GATEWAYS.get(s_.get("gateway") or "", "")
            l["dia"] = s_.get("dia_vencimento") or cfg.get("dia_vencimento")
            l["personalizada"] = bool(s_.get("academia_recebedora_id") or s_.get("gateway")
                                      or s_.get("dia_vencimento") or s_.get("dias_aviso") is not None)
        recebedora = next((c for c in contas if c["id"] == cfg.get("academia_recebedora_id")), None)
        return render_template("saas/admin_lista.html", cfg=cfg, linhas=linhas, contas=contas,
                               recebedora=recebedora, gateways=saas.GATEWAYS, hoje=hoje)
    finally:
        cur.close(); conn.close()


@bp_saas.route("/sistema/assinaturas/<int:academia_id>", methods=["GET", "POST"])
@login_required
@somente_admin
def admin_academia(academia_id):
    conn, cur = _db()
    try:
        cur.execute("SELECT id, nome FROM academias WHERE id = %s", (academia_id,))
        academia = cur.fetchone()
        if not academia:
            flash("Academia não encontrada.", "danger")
            return redirect(url_for("saas.admin_lista"))
        if request.method == "POST" and request.form.get("acao") == "config":
            dia = request.form.get("dia_vencimento", type=int)
            aviso_ = request.form.get("dias_aviso", type=int)
            conta = request.form.get("academia_recebedora_id", type=int)
            gw = (request.form.get("gateway") or "").strip() or None
            if gw and gw not in saas.GATEWAYS:
                gw = None
            cur.execute(
                """INSERT INTO saas_assinatura (academia_id, dia_vencimento, dias_aviso, academia_recebedora_id, gateway)
                   VALUES (%s, %s, %s, %s, %s)
                   ON DUPLICATE KEY UPDATE dia_vencimento = VALUES(dia_vencimento), dias_aviso = VALUES(dias_aviso),
                       academia_recebedora_id = VALUES(academia_recebedora_id), gateway = VALUES(gateway)""",
                (academia_id, max(1, min(28, dia)) if dia else None,
                 max(0, min(30, aviso_)) if aviso_ is not None else None, conta or None, gw))
            n = saas.realinhar_vencimentos(cur, academia_id)
            conn.commit()
            flash("Configuração da academia salva." + (f" {n} fatura(s) com vencimento ajustado." if n else ""),
                  "success")
            return redirect(url_for("saas.admin_academia", academia_id=academia_id))
        if request.method == "POST":
            fid = request.form.get("fatura_id", type=int)
            acao = request.form.get("acao")
            cur.execute("SELECT id FROM saas_fatura WHERE id = %s AND academia_id = %s", (fid, academia_id))
            if not cur.fetchone():
                flash("Fatura não encontrada.", "danger")
            elif acao in ("baixar", "confirmar"):
                forma = "PIX (comprovante)" if acao == "confirmar" else "Manual"
                ok = saas.baixar(cur, fid, _valor(request.form.get("valor")) or None, forma,
                                 getattr(current_user, "id", None))
                flash("Pagamento registrado." if ok else "Esta fatura não está em aberto.",
                      "success" if ok else "warning")
            elif acao == "recusar":
                cur.execute("""UPDATE saas_fatura SET comprovante_url = NULL, comprovante_em = NULL,
                                      comprovante_obs = NULL WHERE id = %s AND status = 'pendente'""", (fid,))
                flash("Comprovante recusado. A fatura continua em aberto.", "warning")
            elif acao == "cancelar":
                cur.execute("UPDATE saas_fatura SET status='cancelado' WHERE id=%s AND status='pendente'", (fid,))
                flash("Fatura cancelada." if cur.rowcount else "Esta fatura não está em aberto.",
                      "success" if cur.rowcount else "warning")
            elif acao == "reabrir":
                cur.execute("""UPDATE saas_fatura SET status='pendente', pago_em=NULL, valor_pago=NULL,
                                      forma=NULL, baixado_por=NULL WHERE id=%s AND status<>'pendente'""", (fid,))
                flash("Fatura reaberta.", "success")
            conn.commit()
            return redirect(url_for("saas.admin_academia", academia_id=academia_id))
        r = saas.resumo(cur, academia_id)
        conn.commit()
        return render_template("saas/admin_academia.html", academia=academia, padrao=saas.config(cur),
                               contas=_contas(cur), gateways=saas.GATEWAYS, **r)
    finally:
        cur.close(); conn.close()


# --------------------------------------------------------------- academia

def _academia_do_gestor():
    """Academia em foco, se o usuário for gestor dela (ou admin)."""
    if not (current_user.has_role("gestor_academia") or current_user.has_role("admin")):
        return None
    from blueprints.academia.routes import _get_academia_gerenciamento
    aid, _ = _get_academia_gerenciamento()
    return aid


@bp_saas.route("/assinatura")
@login_required
def minha():
    aid = _academia_do_gestor()
    if not aid:
        flash("Só o gestor da academia vê a assinatura do sistema.", "warning")
        return redirect(url_for("painel.home"))
    conn, cur = _db()
    try:
        cur.execute("SELECT id, nome FROM academias WHERE id = %s", (aid,))
        academia = cur.fetchone()
        r = saas.resumo(cur, aid)
        conn.commit()
        pix = saas.pix_da_conta(cur, aid, r["proxima"]) if r["proxima"] else None
        app_ok = False
        if r["proxima"]:
            from blueprints.financeiro.routes import _gateway_config_academia, saas_gateway_configurado
            conta = _gateway_config_academia(r["config"]["academia_recebedora_id"]) or {}
            meio = r["config"]["gateway"] or (conta.get("gateway_pagamento") or "").lower()
            app_ok = bool(meio) and saas_gateway_configurado(conta, meio)
            r["meio_nome"] = saas.GATEWAYS.get(meio, "")
        return render_template("saas/minha.html", academia_saas=academia, pix=pix, app_ok=app_ok, **r)
    finally:
        cur.close(); conn.close()


@bp_saas.route("/assinatura/comprovante/<int:fatura_id>", methods=["POST"])
@login_required
def comprovante(fatura_id):
    """PIX pago por fora: o gestor anexa o comprovante e o admin confirma a baixa."""
    import os
    from utils.upload_seguro import UploadInvalido, nome_seguro, validar_upload
    aid = _academia_do_gestor()
    conn, cur = _db()
    try:
        cur.execute("SELECT academia_id, status FROM saas_fatura WHERE id = %s", (fatura_id,))
        f = cur.fetchone()
        if not f or (f["academia_id"] != aid and not current_user.has_role("admin")):
            flash("Fatura não encontrada.", "danger")
            return redirect(url_for("saas.minha"))
        if f["status"] != "pendente":
            flash("Esta fatura não está em aberto.", "warning")
            return redirect(url_for("saas.minha"))
        arquivo = request.files.get("comprovante")
        try:
            ext = validar_upload(arquivo, categorias=["comprovante"])
        except UploadInvalido as e:
            flash(str(e), "danger")
            return redirect(url_for("saas.minha") + "#pagar")
        fn = f"comprovantes/{nome_seguro(f'saas_{fatura_id}', ext)}"
        pasta = os.path.join(current_app.root_path, "static", "uploads", "comprovantes")
        os.makedirs(pasta, exist_ok=True)
        arquivo.save(os.path.join(current_app.root_path, "static", "uploads", fn))
        cur.execute("""UPDATE saas_fatura SET comprovante_url = %s, comprovante_em = NOW(), comprovante_obs = %s
                       WHERE id = %s""", (fn, (request.form.get("obs") or "").strip()[:255] or None, fatura_id))
        conn.commit()
        flash("Comprovante enviado. Assim que for conferido, a fatura aparece como paga.", "success")
        return redirect(url_for("saas.minha"))
    finally:
        cur.close(); conn.close()


@bp_saas.route("/assinatura/pagar/<int:fatura_id>", methods=["GET", "POST"])
@login_required
def pagar(fatura_id):
    """Emite (ou reaproveita) a cobrança. Link de checkout: redireciona para ele.
    PIX: mostra o QR e o copia e cola aqui."""
    aid = _academia_do_gestor()
    conn, cur = _db()
    try:
        cur.execute("SELECT academia_id FROM saas_fatura WHERE id = %s", (fatura_id,))
        f = cur.fetchone()
        if not f or (f["academia_id"] != aid and not current_user.has_role("admin")):
            flash("Fatura não encontrada.", "danger")
            return redirect(url_for("saas.minha"))
        from blueprints.financeiro.routes import saas_emitir
        try:
            f = saas.emitir(cur, fatura_id, saas_emitir, {
                "nome": current_user.nome, "cpf": getattr(current_user, "cpf", None),
                "email": getattr(current_user, "email", None)})
            conn.commit()
        except Exception as e:                                       # noqa: BLE001
            conn.rollback()
            current_app.logger.error("Cobrança da assinatura %s falhou: %s", fatura_id, e, exc_info=True)
            flash(f"Não foi possível gerar o pagamento agora: {e}", "danger")
            return redirect(url_for("saas.minha"))
        if f.get("link") and not f.get("pix_copia_cola"):
            return redirect(f["link"])
        qr = None
        if f.get("pix_copia_cola"):
            try:
                from utils.qrcode_util import gerar_qr_base64
                qr = gerar_qr_base64(f["pix_copia_cola"])
            except Exception:
                qr = None
        return render_template("saas/pagar.html", f=f, qr=qr, meio=saas.GATEWAYS.get(f.get("gateway") or "", ""))
    finally:
        cur.close(); conn.close()
