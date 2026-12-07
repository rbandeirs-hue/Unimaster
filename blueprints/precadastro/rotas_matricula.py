"""Matrícula na gestão: pagamento, cupom, valor e reenvio; cadastro de cupons.
Mesmo blueprint do pré-cadastro."""
from datetime import datetime, date
from flask import render_template, request, redirect, url_for, flash, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from blueprints.usuarios.routes import _referrer_seguro

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _aplicar_cupom, _get_academia_filtro, bp_precadastro,
)


@bp_precadastro.route("/valor-matricula", methods=["POST"])
@login_required
def salvar_valor_matricula():
    """Define o valor da matrícula da academia (usado no link de matrícula)."""
    academia_id, _ = _get_academia_filtro()
    if not academia_id:
        flash("Selecione uma academia.", "warning")
        return redirect(url_for("precadastro.lista"))
    raw = (request.form.get("valor_matricula") or "").strip().replace(".", "").replace(",", ".") \
        if ("," in (request.form.get("valor_matricula") or "")) else (request.form.get("valor_matricula") or "").strip()
    try:
        valor = float(raw) if raw else None
        if valor is not None and valor < 0:
            valor = None
    except (TypeError, ValueError):
        valor = None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("UPDATE academias SET valor_matricula = %s WHERE id = %s", (valor, academia_id))
        conn.commit()
        flash("Valor da matrícula salvo.", "success")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Erro ao salvar valor_matricula: {e}")
        flash("Erro ao salvar o valor.", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("precadastro.lista", academia_id=academia_id))


@bp_precadastro.route("/cupons", methods=["GET", "POST"])
@login_required
def cupons():
    """Gerencia os cupons de desconto de matrícula da academia."""
    academia_id, academias = _get_academia_filtro()
    if not academia_id:
        flash("Selecione uma academia.", "warning")
        return redirect(url_for("precadastro.lista"))
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    if request.method == "POST":
        codigo = (request.form.get("codigo") or "").strip().upper()
        tipo = (request.form.get("tipo") or "percentual").strip().lower()
        if tipo not in ("percentual", "valor"):
            tipo = "percentual"
        uso = (request.form.get("uso") or "todos").strip().lower()
        if uso not in ("todos", "unico"):
            uso = "todos"
        _vr = (request.form.get("valor") or "").strip().replace(",", ".")
        try:
            valor = float(_vr) if _vr else 0.0
        except ValueError:
            valor = 0.0
        validade_inicio = request.form.get("validade_inicio") or None
        validade_fim = request.form.get("validade_fim") or None
        mostrar_form = 1 if request.form.get("mostrar_form") == "1" else 0
        if not codigo or valor <= 0:
            flash("Informe um código e um valor de desconto válido.", "danger")
        else:
            try:
                cur.execute(
                    """INSERT INTO cupons_matricula
                       (id_academia, codigo, tipo, valor, uso, validade_inicio, validade_fim, mostrar_form, ativo)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1)""",
                    (academia_id, codigo, tipo, valor, uso, validade_inicio, validade_fim, mostrar_form),
                )
                conn.commit()
                flash(f"Cupom {codigo} criado.", "success")
            except Exception as e:
                conn.rollback()
                if "Duplicate" in str(e):
                    flash("Já existe um cupom com esse código nesta academia.", "danger")
                else:
                    flash("Erro ao criar o cupom.", "danger")
                    current_app.logger.error(f"Erro cupom: {e}")
    cur.execute(
        "SELECT * FROM cupons_matricula WHERE id_academia=%s ORDER BY ativo DESC, criado_em DESC",
        (academia_id,),
    )
    lista_cupons = cur.fetchall()

    # Estatísticas do topo
    cupons_ativos = sum(1 for c in lista_cupons if c.get("ativo"))
    visiveis = sum(1 for c in lista_cupons if c.get("ativo") and c.get("mostrar_form"))
    usados_mes = 0
    desconto_mes = 0.0
    try:
        cur.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(matricula_desconto), 0) AS d
               FROM pre_cadastro
               WHERE academia_id=%s AND matricula_cupom IS NOT NULL
                 AND YEAR(created_at)=YEAR(CURDATE()) AND MONTH(created_at)=MONTH(CURDATE())""",
            (academia_id,),
        )
        _r = cur.fetchone() or {}
        usados_mes = int(_r.get("n") or 0)
        desconto_mes = float(_r.get("d") or 0)
    except Exception:
        usados_mes, desconto_mes = 0, 0.0

    _meses = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
              "agosto", "setembro", "outubro", "novembro", "dezembro"]
    _hoje = date.today()
    mes_label = f"{_meses[_hoje.month - 1]} de {_hoje.year}"

    cur.close()
    conn.close()
    return render_template(
        "precadastro/cupons.html",
        cupons=lista_cupons, academias=academias, academia_id=academia_id,
        cupons_ativos=cupons_ativos, visiveis=visiveis,
        usados_mes=usados_mes, desconto_mes=desconto_mes, mes_label=mes_label, hoje=_hoje,
    )


@bp_precadastro.route("/cupons/<int:cupom_id>/toggle", methods=["POST"])
@login_required
def cupom_toggle(cupom_id):
    academia_id, _ = _get_academia_filtro()
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute("UPDATE cupons_matricula SET ativo = 1 - ativo WHERE id=%s AND id_academia=%s", (cupom_id, academia_id))
    conn.commit(); cur.close(); conn.close()
    return redirect(url_for("precadastro.cupons", academia_id=academia_id))


@bp_precadastro.route("/cupons/<int:cupom_id>/excluir", methods=["POST"])
@login_required
def cupom_excluir(cupom_id):
    academia_id, _ = _get_academia_filtro()
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute("DELETE FROM cupons_matricula WHERE id=%s AND id_academia=%s", (cupom_id, academia_id))
    conn.commit(); cur.close(); conn.close()
    flash("Cupom excluído.", "success")
    return redirect(url_for("precadastro.cupons", academia_id=academia_id))


def _quer_parcial():
    """True quando a tela foi pedida para dentro de um modal (fetch da lista).

    A mesma rota serve a página cheia e o fragmento — assim o link continua
    funcionando se o JS falhar, e não há dois templates para manter."""
    return (request.args.get("parcial") == "1"
            or request.headers.get("X-Requested-With") == "XMLHttpRequest")


@bp_precadastro.route("/<int:precad_id>/pagamento")
@login_required
def matricula_pagamento(precad_id):
    """Mostra o link/QR de pagamento da matrícula de um pré-cadastro (para reenviar)."""
    academia_id, _ = _get_academia_filtro()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute(
        """SELECT p.*, ac.nome AS academia_nome
           FROM pre_cadastro p LEFT JOIN academias ac ON ac.id = p.academia_id
           WHERE p.id = %s""",
        (precad_id,),
    )
    p = cur.fetchone()
    cur.close(); conn.close()
    if not p:
        flash("Pré-cadastro não encontrado.", "danger")
        return redirect(url_for("precadastro.lista"))
    if academia_id and p["academia_id"] != academia_id and not current_user.has_role("admin"):
        flash("Sem permissão.", "danger")
        return redirect(url_for("precadastro.lista"))
    # Sem link ainda não é motivo para barrar: esta tela também é onde se troca o
    # cupom e se dá a baixa manual, e a reemissão da cobrança pode ter falhado.
    # Só pré-cadastro que nunca foi matrícula não tem o que mostrar aqui.
    if not any((p.get("matricula_link"), p.get("matricula_qrcode"),
                p.get("matricula_valor"), p.get("matricula_status"))):
        flash("Este pré-cadastro não tem matrícula com cobrança.", "warning")
        return redirect(url_for("precadastro.lista", academia_id=p["academia_id"]))
    back_url = _referrer_seguro(None) or url_for("precadastro.lista", academia_id=p["academia_id"])
    cupons_disp = _cupons_ativos(p["academia_id"])
    if _quer_parcial():
        return render_template("precadastro/_matricula_pagamento_conteudo.html",
                               p=p, back_url=back_url, cupons_disp=cupons_disp)
    return render_template("precadastro/matricula_pagamento.html",
                           p=p, back_url=back_url, cupons_disp=cupons_disp)


def _cupons_ativos(academia_id):
    """Cupons ativos da academia, para o seletor de troca. Nunca levanta."""
    try:
        conn = get_db_connection(); cur = conn.cursor(dictionary=True)
        try:
            cur.execute(
                """SELECT codigo, tipo, valor FROM cupons_matricula
                   WHERE id_academia=%s AND ativo=1 ORDER BY codigo""",
                (academia_id,),
            )
            return cur.fetchall() or []
        finally:
            cur.close(); conn.close()
    except Exception:
        return []


def _regerar_cobranca_matricula(p, valor):
    """Reemite a cobrança online da matrícula com o novo valor.

    Devolve o link novo, ou None quando não deu (academia sem gateway, valor
    abaixo do mínimo do gateway, serviço fora do ar). Nesse caso apaga a
    cobrança anterior: ela está com o valor errado, e um link errado no bolso
    da secretaria é pior do que link nenhum.
    """
    conn = get_db_connection(); cur = conn.cursor()
    try:
        r = None
        try:
            from blueprints.financeiro.routes import gerar_cobranca_matricula
            endereco = {"cep": p.get("cep"), "street": p.get("rua"),
                        "neighborhood": p.get("bairro"), "number": p.get("numero")}
            cpf_pag = "".join(filter(
                str.isdigit,
                str(p.get("responsavel_financeiro_cpf") or p.get("cpf") or ""),
            ))
            r = gerar_cobranca_matricula(
                p["academia_id"],
                nome=p.get("responsavel_financeiro_nome") or p.get("nome"),
                cpf=cpf_pag, email=p.get("email"), telefone=p.get("telefone"),
                valor=valor, precad_id=p["id"],
                descricao=f"Matrícula - {p.get('nome')}", endereco=endereco,
            )
        except Exception as e:
            current_app.logger.error(
                f"Trocar cupom: reemissão da cobrança falhou (precad {p['id']}): {e}", exc_info=True)
        if not r:
            cur.execute(
                """UPDATE pre_cadastro SET matricula_gateway=NULL, matricula_payment_id=NULL,
                       matricula_link=NULL, matricula_qrcode=NULL, matricula_copia_cola=NULL
                   WHERE id=%s""",
                (p["id"],),
            )
            conn.commit()
            return None
        qr = r.get("pix_qrcode")
        if not qr and r.get("boleto_url"):
            try:
                from utils.qrcode_util import gerar_qr_base64
                qr = gerar_qr_base64(r.get("boleto_url"))
            except Exception:
                qr = None
        cur.execute(
            """UPDATE pre_cadastro SET matricula_gateway=%s, matricula_payment_id=%s,
                   matricula_link=%s, matricula_qrcode=%s, matricula_copia_cola=%s,
                   matricula_status='pendente'
               WHERE id=%s""",
            (r.get("gateway"), r.get("payment_id"), r.get("boleto_url"), qr,
             r.get("pix_copia_cola"), p["id"]),
        )
        conn.commit()
        return r.get("boleto_url")
    finally:
        cur.close(); conn.close()


@bp_precadastro.route("/<int:precad_id>/trocar-cupom", methods=["POST"])
@login_required
def matricula_trocar_cupom(precad_id):
    """Troca (ou remove) o cupom de desconto de uma matrícula ainda não paga.

    O cupom é digitado pela própria pessoa no formulário público, então errar o
    código é comum — e não havia como corrigir depois: o valor ficava travado no
    desconto errado e o link de pagamento já saía com ele. Recalcula o desconto
    sobre o valor original, acerta o contador de usos dos dois cupons e reemite
    a cobrança, porque a antiga carrega o valor velho.
    """
    academia_id, _ = _get_academia_filtro()
    destino = _referrer_seguro(None) or url_for("precadastro.lista", academia_id=academia_id)
    novo_codigo = (request.form.get("cupom") or "").strip().upper()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT p.*, ac.nome AS academia_nome
               FROM pre_cadastro p LEFT JOIN academias ac ON ac.id = p.academia_id
               WHERE p.id = %s""",
            (precad_id,),
        )
        p = cur.fetchone()
        if not p:
            flash("Pré-cadastro não encontrado.", "danger")
            return redirect(destino)
        if academia_id and p["academia_id"] != academia_id and not current_user.has_role("admin"):
            flash("Sem permissão.", "danger")
            return redirect(destino)
        if (p.get("matricula_status") or "").lower() == "pago":
            flash("A matrícula já está paga — o cupom não pode mais ser trocado.", "warning")
            return redirect(destino)

        acad_id = p["academia_id"]
        # O valor cheio é a base do recálculo. Matrícula antiga pode ter ficado
        # sem `matricula_valor_original`; aí o valor atual é o que temos.
        base = float(p.get("matricula_valor_original") or p.get("matricula_valor") or 0)
        if base <= 0:
            flash("Esta matrícula não tem valor definido — ajuste o valor antes de aplicar cupom.", "warning")
            return redirect(destino)

        antigo = (p.get("matricula_cupom") or "").strip().upper()
        if novo_codigo == antigo:
            flash("O cupom informado já é o que está aplicado.", "info")
            return redirect(destino)

        if novo_codigo:
            cupom_obj, desconto, valor_final, msg = _aplicar_cupom(cur, acad_id, novo_codigo, base)
            if not cupom_obj:
                flash(msg or "Cupom inválido.", "danger")
                return redirect(destino)
        else:
            # Código vazio = tirar o desconto e voltar ao valor cheio.
            cupom_obj, desconto, valor_final = None, 0.0, base

        valor_antes = float(p.get("matricula_valor") or 0)

        # Contador de usos: devolve o do cupom errado e consome o do certo.
        if antigo:
            cur.execute(
                "UPDATE cupons_matricula SET usos = GREATEST(usos - 1, 0) "
                "WHERE id_academia=%s AND UPPER(codigo)=%s",
                (acad_id, antigo),
            )
        if cupom_obj:
            cur.execute("UPDATE cupons_matricula SET usos = usos + 1 WHERE id=%s", (cupom_obj["id"],))

        cur.execute(
            """UPDATE pre_cadastro
               SET matricula_cupom=%s, matricula_desconto=%s,
                   matricula_valor=%s, matricula_valor_original=%s
               WHERE id=%s""",
            (novo_codigo or None, desconto, valor_final, base, precad_id),
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Erro ao trocar cupom (precad {precad_id}): {e}", exc_info=True)
        flash(f"Erro ao trocar o cupom: {e}", "danger")
        return redirect(destino)
    finally:
        cur.close(); conn.close()

    def _fmt(v):
        return f"R$ {float(v):.2f}".replace(".", ",")

    resumo = (f"Cupom de {p.get('nome')}: {antigo or 'nenhum'} → {novo_codigo or 'nenhum'}. "
              f"Valor: {_fmt(valor_antes)} → {_fmt(valor_final)}.")
    if _regerar_cobranca_matricula(p, valor_final):
        flash(resumo + " Link de pagamento reemitido com o valor novo.", "success")
    else:
        flash(resumo + " Não foi possível reemitir a cobrança online, então o link antigo foi "
                       "removido para ninguém pagar o valor errado — gere a cobrança de novo "
                       "ou receba por fora.", "warning")
    return redirect(destino)


@bp_precadastro.route("/<int:precad_id>/registrar-pagamento", methods=["GET", "POST"])
@login_required
def matricula_registrar_pagamento(precad_id):
    """Baixa manual da matrícula — para quem pagou por fora da cobrança online.

    O pagamento automático nem sempre funciona (gateway fora do ar, a pessoa
    manda PIX direto para a chave da academia). Sem isso a secretaria ficava
    sem como marcar a matrícula como paga e o dinheiro não entrava no
    financeiro. Usa a mesma rotina do webhook, então a receita e o razão saem
    idênticos aos da baixa automática.
    """
    academia_id, _ = _get_academia_filtro()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT p.*, ac.nome AS academia_nome, ac.valor_matricula
               FROM pre_cadastro p LEFT JOIN academias ac ON ac.id = p.academia_id
               WHERE p.id = %s""",
            (precad_id,),
        )
        p = cur.fetchone()
        if not p:
            flash("Pré-cadastro não encontrado.", "danger")
            return redirect(url_for("precadastro.lista"))
        if academia_id and p["academia_id"] != academia_id and not current_user.has_role("admin"):
            flash("Sem permissão.", "danger")
            return redirect(url_for("precadastro.lista"))

        destino = url_for("precadastro.lista", academia_id=p["academia_id"])
        if (p.get("matricula_status") or "") == "pago":
            if _quer_parcial():
                from markupsafe import escape
                return ('<p class="text-success mb-0"><i class="bi bi-check2-circle me-1"></i>'
                        "A matrícula de %s já está paga.</p>" % escape(p.get("nome") or ""))
            flash("A matrícula de " + (p.get("nome") or "") + " já está paga.", "info")
            return redirect(destino)

        cur.execute(
            """SELECT id, nome FROM formas_pagamento
               WHERE id_academia = %s AND COALESCE(ativo, 1) = 1
               ORDER BY ordem, nome""",
            (p["academia_id"],),
        )
        formas = cur.fetchall()
    finally:
        cur.close()
        conn.close()

    if request.method == "GET":
        sugerido = p.get("matricula_valor") or p.get("valor_matricula") or 0
        ctx = dict(p=p, formas=formas, valor_sugerido=float(sugerido or 0),
                   hoje=date.today().isoformat(),
                   back_url=_referrer_seguro(None) or destino)
        if _quer_parcial():
            return render_template("precadastro/_matricula_registrar_conteudo.html", **ctx)
        return render_template("precadastro/registrar_pagamento_matricula.html", **ctx)

    bruto = (request.form.get("valor") or "").strip()
    if "," in bruto:
        bruto = bruto.replace(".", "").replace(",", ".")
    try:
        valor = round(float(bruto), 2)
    except (TypeError, ValueError):
        valor = 0.0
    if valor <= 0:
        flash("Informe o valor recebido da matrícula.", "danger")
        return redirect(url_for("precadastro.matricula_registrar_pagamento", precad_id=precad_id))

    try:
        data_pag = datetime.strptime((request.form.get("data_pagamento") or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        data_pag = date.today()
    if data_pag > date.today():
        flash("A data do pagamento não pode ser no futuro.", "danger")
        return redirect(url_for("precadastro.matricula_registrar_pagamento", precad_id=precad_id))

    forma_id = request.form.get("id_forma_pagamento", type=int)
    if forma_id and forma_id not in [f["id"] for f in formas]:
        forma_id = None
    notificar = request.form.get("notificar_whatsapp") == "1"

    from blueprints.financeiro.routes import _baixar_matricula_paga

    ok = _baixar_matricula_paga(
        precad_id=precad_id, valor=valor, data_pagamento=data_pag,
        id_forma_pagamento=forma_id, manual=True, notificar=notificar,
    )
    if ok:
        flash(
            "Matrícula de " + (p.get("nome") or "") + " registrada como paga "
            "(R$ %.2f) e lançada no financeiro." % valor
            + (" Confirmação enviada por WhatsApp." if notificar else ""),
            "success",
        )
    else:
        flash("Não foi possível registrar o pagamento da matrícula.", "danger")
    return redirect(destino)


@bp_precadastro.route("/<int:precad_id>/reenviar-email", methods=["POST"])
@login_required
def matricula_reenviar_email(precad_id):
    """Reenvia o link de pagamento da matrícula ao e-mail do responsável financeiro."""
    academia_id, _ = _get_academia_filtro()
    destino = _referrer_seguro(None) or url_for("precadastro.lista")
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute(
        """SELECT p.*, ac.nome AS academia_nome
           FROM pre_cadastro p LEFT JOIN academias ac ON ac.id = p.academia_id
           WHERE p.id = %s""",
        (precad_id,),
    )
    p = cur.fetchone()
    cur.close(); conn.close()
    if not p:
        flash("Pré-cadastro não encontrado.", "danger")
        return redirect(destino)
    if academia_id and p["academia_id"] != academia_id and not current_user.has_role("admin"):
        flash("Sem permissão.", "danger")
        return redirect(destino)
    if not p.get("email"):
        flash("Este cadastro não tem e-mail para envio.", "warning")
        return redirect(destino)
    if not p.get("matricula_link"):
        flash("Esta matrícula não tem link de pagamento gerado.", "warning")
        return redirect(destino)
    from utils.email_utils import enviar_email_link_pagamento
    ok = enviar_email_link_pagamento(
        p["email"], p.get("responsavel_financeiro_nome") or p.get("nome"),
        p.get("academia_nome") or "", p.get("matricula_link"),
        p.get("matricula_valor"), p.get("matricula_copia_cola"),
    )
    flash("Link reenviado por e-mail para " + p["email"] + "." if ok else
          "Não foi possível enviar o e-mail (verifique a configuração de e-mail).",
          "success" if ok else "danger")
    return redirect(destino)
