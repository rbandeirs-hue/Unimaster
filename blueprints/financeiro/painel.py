"""
Painel Financeiro — porte do mockup "Sistema financeiro para academia".

Sete telas (Dashboard, Alunos, Planos, Descontos, Gerar Cobranças, Mensalidades
e Histórico) com layout próprio, servidas em Jinja + CSS puro. Nada de React,
Vite ou Tailwind: o design foi traduzido para `static/css/pages/financeiro_painel.css`.

As funções reaproveitam o que já existe no blueprint financeiro — sobretudo
`_registrar_pagamento_e_receita`, que cuida de juros, desconto e lançamento da
receita ao dar baixa numa mensalidade.
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, current_app)
from flask_login import login_required, current_user

from config import get_db_connection
from utils.planos_modalidade import filtrar_contexto as filtrar_planos
from utils.contexto_logo import buscar_logo_url
from blueprints.financeiro.routes import (_get_academia_id, _status_efetivo,
                                          _registrar_pagamento_e_receita,
                                          _ma_enriquecer_exibicao,
                                          _gateway_config_academia, _gateway_ativo)
from utils.graduacao_modalidade import sql_join_faixa as _join_faixa

bp_financeiro_painel = Blueprint(
    "financeiro_painel", __name__, url_prefix="/financeiro/painel"
)


@bp_financeiro_painel.before_request
def _exige_modo_academia_painel():
    """Gestão financeira é do modo academia — a mesma regra do outro blueprint.

    O painel nasceu sem esta trava, então a regra valia ou não conforme a URL:
    `/financeiro/relatorios` recusava fora do modo academia e
    `/financeiro/painel/dashboard` abria — sendo que `financeiro.dashboard` só
    redireciona para cá.
    """
    from blueprints.financeiro.routes import _financeiro_exige_modo_academia
    return _financeiro_exige_modo_academia()


@bp_financeiro_painel.before_request
def _exige_modulo_financeiro_painel():
    """Mesma trava do blueprint financeiro — ver `_exige_modulo_financeiro`."""
    try:
        from utils.modulos import tem_financeiro
        academia_id = _get_academia_id()
        if academia_id and not tem_financeiro(academia_id):
            flash("Esta academia não usa o módulo financeiro. "
                  "Para ativar, vá em Configurações da academia.", "warning")
            return redirect(url_for("painel.home"))
    except Exception:
        return None
    return None

# Blueprint sem prefixo: o link curto precisa ser curto mesmo (/p/<token>).
bp_link_pagamento = Blueprint("link_pagamento", __name__)


def _wa_link(numero, texto):
    """Link wa.me da academia com a mensagem já escrita."""
    from urllib.parse import quote

    digitos = "".join(c for c in str(numero or "") if c.isdigit())
    if not digitos:
        return None
    if not digitos.startswith("55"):
        digitos = "55" + digitos
    return f"https://wa.me/{digitos}?text={quote(texto)}"


def _dados_pagamento_publico(origem, registro_id):
    """Tudo que a página pública de pagamento precisa mostrar.

    Gera a cobrança no gateway **na hora do clique** quando ela ainda não
    existe. Antes o link só funcionava se alguém tivesse emitido a cobrança
    antes; quem clicava numa mensalidade recém-criada caía em "pagamento
    indisponível" e ficava sem como pagar.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if origem == "mensalidade":
            cur.execute(
                """SELECT ma.id, ma.aluno_id, ma.valor, ma.valor_pago, ma.status,
                          ma.status_pagamento, ma.data_vencimento, ma.data_pagamento,
                          ma.valor_original, ma.desconto_aplicado, ma.id_desconto,
                          COALESCE(ma.remover_juros, 0) AS remover_juros,
                          ma.asaas_tipo, ma.asaas_boleto_url, ma.asaas_pix_qrcode,
                          ma.asaas_pix_copia_cola,
                          m.nome AS plano_nome,
                          COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                          COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                          COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia,
                          a.nome AS aluno_nome, a.id_academia,
                          ac.nome AS academia_nome, ac.whatsapp_numero, ac.telefone,
                          ac.cidade AS academia_cidade,
                          ac.pix_chave, ac.pix_tipo, ac.pix_beneficiario, ac.pix_cidade
                   FROM mensalidade_aluno ma
                   JOIN mensalidades m ON m.id = ma.mensalidade_id
                   JOIN alunos a ON a.id = ma.aluno_id
                   LEFT JOIN academias ac ON ac.id = a.id_academia
                   WHERE ma.id = %s""",
                (registro_id,),
            )
        else:
            cur.execute(
                """SELECT ca.id, ca.aluno_id, ca.valor, ca.valor_pago, ca.status,
                          ca.data_vencimento, ca.data_pagamento, ca.descricao,
                          ca.asaas_tipo, ca.asaas_boleto_url, ca.asaas_pix_qrcode,
                          ca.asaas_pix_copia_cola,
                          a.nome AS aluno_nome, a.id_academia,
                          ac.nome AS academia_nome, ac.whatsapp_numero, ac.telefone,
                          ac.cidade AS academia_cidade,
                          ac.pix_chave, ac.pix_tipo, ac.pix_beneficiario, ac.pix_cidade
                   FROM cobranca_avulsa ca
                   JOIN alunos a ON a.id = ca.aluno_id
                   LEFT JOIN academias ac ON ac.id = a.id_academia
                   WHERE ca.id = %s""",
                (registro_id,),
            )
        reg = cur.fetchone()
    except Exception as e:
        current_app.logger.error(f"Pagamento público {origem}/{registro_id}: {e}")
        reg = None
    finally:
        cur.close()
        conn.close()

    if not reg:
        return None

    status = (reg.get("status") or "").lower()
    pago = status == "pago" or (reg.get("status_pagamento") or "").lower() == "pago"
    cancelado = status == "cancelado"

    if origem == "mensalidade":
        try:
            _ma_enriquecer_exibicao(reg, reg.get("aluno_id"), reg.get("id_academia"))
        except Exception:
            reg.setdefault("valor_final", float(reg.get("valor") or 0))
    else:
        reg.setdefault("valor_final", float(reg.get("valor") or 0))

    # Emissão sob demanda: só para o que ainda dá para pagar, e só quando falta.
    if origem == "mensalidade" and not pago and not cancelado and not (reg.get("asaas_boleto_url") or "").strip():
        try:
            from utils.whatsapp_lembretes import garantir_cobranca_online

            garantir_cobranca_online(reg, reg.get("id_academia"))
            # A rotina só devolve link e copia-e-cola no dicionário; o QR e o
            # tipo ficam apenas no banco. Sem reler, a primeira visita — a que
            # acabou de emitir — mostraria a página sem o QR Code.
            c2 = get_db_connection()
            k2 = c2.cursor(dictionary=True)
            try:
                k2.execute(
                    """SELECT asaas_tipo, asaas_boleto_url, asaas_pix_qrcode,
                              asaas_pix_copia_cola
                       FROM mensalidade_aluno WHERE id = %s""",
                    (registro_id,),
                )
                reg.update(k2.fetchone() or {})
            finally:
                k2.close()
                c2.close()
        except Exception as e:
            current_app.logger.warning(
                f"Pagamento público: falha ao emitir cobrança da mensalidade {registro_id}: {e}")

    venc = reg.get("data_vencimento")
    dias_atraso = 0
    if venc and not pago:
        try:
            dias_atraso = max(0, (date.today() - venc).days)
        except TypeError:
            dias_atraso = 0

    rotulo = reg.get("plano_nome") or reg.get("descricao") or "Cobrança"
    texto_wa = (
        f"Olá! Segue o comprovante do PIX de {reg.get('aluno_nome') or ''} "
        f"referente a {rotulo}"
        + (f" com vencimento em {venc.strftime('%d/%m/%Y')}" if venc else "")
        + "."
    )

    # PIX da própria academia: montado na hora, com o valor já embutido, e
    # independente do gateway — é o que continua funcionando quando ele falha.
    pix_academia = None
    if not pago and not cancelado and (reg.get("pix_chave") or "").strip():
        try:
            from utils.pix_brcode import montar_brcode, qrcode_base64

            codigo = montar_brcode(
                reg.get("pix_chave"),
                reg.get("pix_beneficiario") or reg.get("academia_nome"),
                reg.get("pix_cidade") or reg.get("academia_cidade") or "",
                float(reg.get("valor_final") or reg.get("valor") or 0),
                tipo=reg.get("pix_tipo"),
            )
            if codigo:
                pix_academia = {
                    "codigo": codigo,
                    "qrcode": qrcode_base64(codigo),
                    "beneficiario": reg.get("pix_beneficiario") or reg.get("academia_nome"),
                }
        except Exception as e:
            current_app.logger.warning(
                f"Pagamento público: falha ao montar o PIX da academia: {e}")

    return {
        "reg": reg,
        "pix_academia": pix_academia,
        "pago": pago,
        "cancelado": cancelado,
        "dias_atraso": dias_atraso,
        "rotulo": rotulo,
        "valor": float(reg.get("valor_final") or reg.get("valor") or 0),
        "link_gateway": (reg.get("asaas_boleto_url") or "").strip() or None,
        "pix_copia_cola": (reg.get("asaas_pix_copia_cola") or "").strip() or None,
        "pix_qrcode": (reg.get("asaas_pix_qrcode") or "").strip() or None,
        "academia_nome": reg.get("academia_nome") or "",
        "wa_url": _wa_link(reg.get("whatsapp_numero") or reg.get("telefone"), texto_wa),
    }


@bp_link_pagamento.route("/p/<token>")
def abrir_pagamento(token):
    """Página pública de pagamento do link curto.

    Público de propósito — quem recebe o WhatsApp não tem login. Antes isto
    redirecionava direto para o gateway; virou tela nossa porque é o único
    lugar onde cabe oferecer o PIX como alternativa e avisar que, pagando por
    PIX, é preciso mandar o comprovante para a academia dar baixa.
    """
    from utils.links_curtos import resolver

    _url, origem, registro_id = resolver(token)
    if not origem:
        return render_template("financeiro/painel/link_indisponivel.html",
                               nao_encontrado=True), 404

    dados = _dados_pagamento_publico(origem, registro_id)
    if not dados or dados["cancelado"]:
        return render_template("financeiro/painel/link_indisponivel.html"), 404

    return render_template("financeiro/painel/pagamento_publico.html", **dados)

MESES_CURTOS = ["", "Jan", "Fev", "Mar", "Abr", "Mai", "Jun",
                "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
MESES_LONGOS = ["", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
                "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]

# Cores das faixas — as sete do mockup, estendidas para as graduações
# compostas do sistema (ex.: "AZUL/AMARELA" usa a cor do primeiro termo).
FAIXA_CORES = {
    "BRANCA": "#e8eaf0",
    "CINZA": "#9ca3af",
    "AZUL": "#3b82f6",
    "AMARELA": "#f5c518",
    "LARANJA": "#f97316",
    "VERDE": "#22c55e",
    "ROXA": "#a855f7",
    "MARROM": "#92400e",
    "PRETA": "#444444",
    "CORAL": "#fb7185",
    "VERMELHA": "#dc2626",
}


def cor_faixa(nome):
    """Cor do ponto da faixa. Usa o primeiro termo das faixas compostas."""
    txt = (str(nome or "")).upper().strip()
    if not txt:
        return "#6b7a99"
    primeiro = txt.replace("-", "/").split("/")[0].strip()
    for chave, cor in FAIXA_CORES.items():
        if primeiro.startswith(chave):
            return cor
    for chave, cor in FAIXA_CORES.items():
        if chave in txt:
            return cor
    return "#6b7a99"


def fmt_moeda(v):
    """R$ 1.234,56 — mesmo formato do mockup (toLocaleString pt-BR)."""
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        n = 0.0
    # Sinal antes do símbolo: "−R$ 2.800,00", não "R$ -2.800,00".
    txt = f"{abs(n):,.2f}".replace(",", "~").replace(".", ",").replace("~", ".")
    return ("−R$ " if n < -0.004 else "R$ ") + txt


def fmt_mes(ano, mes):
    return f"{MESES_CURTOS[mes]} {ano}"


def _dec(valor, padrao="0"):
    try:
        return Decimal(str(valor).replace(",", ".") or padrao)
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(padrao)


def _mes_ref():
    """Mês em foco: ?mes=AAAA-MM, com o mês corrente como padrão."""
    hoje = date.today()
    bruto = (request.args.get("mes") or "").strip()
    if len(bruto) == 7 and bruto[4] == "-":
        try:
            ano, mes = int(bruto[:4]), int(bruto[5:])
            if 1 <= mes <= 12 and 2000 <= ano <= 2100:
                return ano, mes
        except ValueError:
            pass
    return hoje.year, hoje.month


def _meses_disponiveis(ano, mes, qtd=3):
    """O mês em foco e os anteriores, para os botões de período."""
    out = []
    a, m = ano, mes
    for _ in range(qtd):
        out.append({"chave": f"{a:04d}-{m:02d}", "label": fmt_mes(a, m), "ano": a, "mes": m})
        m -= 1
        if m == 0:
            a, m = a - 1, 12
    return out


def _ctx_base(academia_id):
    """Nome/logo da academia e rótulo do mês — o rodapé e o topo da sidebar."""
    hoje = date.today()
    ctx = {
        "academia_id": academia_id,
        "academia_nome": None,
        "academia_logo": None,
        "mes_label_atual": fmt_mes(hoje.year, hoje.month),
        "cor_faixa": cor_faixa,
        "fmt_moeda": fmt_moeda,
        "fmt_mes": fmt_mes,
    }
    if not academia_id:
        return ctx
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT nome FROM academias WHERE id=%s", (academia_id,))
        ctx["academia_nome"] = (cur.fetchone() or {}).get("nome")
    except Exception:
        pass
    finally:
        conn.close()

    # A logo não fica no banco: é um arquivo em static/uploads/logos/academia_<id>.<ext>.
    try:
        ctx["academia_logo"] = buscar_logo_url("academia", academia_id)
    except Exception:
        ctx["academia_logo"] = None

    # Gateway recusando: o aviso vai em todas as telas do financeiro, porque a
    # falha é silenciosa em cada caminho (matrícula vira avulsa, lembrete sai sem
    # link) e o gestor só descobria pela inadimplência semanas depois.
    try:
        from blueprints.financeiro.routes import _erro_gateway_academia
        ctx["gateway_erro"], ctx["gateway_erro_em"] = _erro_gateway_academia(academia_id)
    except Exception:
        ctx["gateway_erro"], ctx["gateway_erro_em"] = None, None
    return ctx


def _sem_academia():
    flash("Selecione uma academia para acessar o financeiro.", "warning")
    return redirect(url_for("painel.home"))


def _volta(endpoint, academia_id, **extra):
    args = dict(extra)
    if academia_id:
        args["academia_id"] = academia_id
    return redirect(url_for(endpoint, **args))


# =====================================================================
# Dashboard
# =====================================================================
@bp_financeiro_painel.route("/")
@bp_financeiro_painel.route("/dashboard")
@login_required
def dashboard():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()
    ant_ano, ant_mes = (ano - 1, 12) if mes == 1 else (ano, mes - 1)

    # Recortes da tela de pendências (não afetam os indicadores do mês).
    busca = (request.args.get("busca") or "").strip()
    situacao = (request.args.get("situacao") or "").strip().lower()
    if situacao not in ("pendente", "atrasado"):
        situacao = ""

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            f"""SELECT ma.id, ma.valor, ma.status, ma.status_pagamento, ma.data_vencimento,
                      a.id AS aluno_id, a.nome AS aluno_nome, a.telefone AS aluno_telefone,
                      g.faixa AS faixa, g.graduacao AS graduacao
               FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               JOIN mensalidades mp ON mp.id = ma.mensalidade_id
               {_join_faixa()}
               WHERE mp.id_academia = %s AND ma.status <> 'cancelado'
                 AND YEAR(ma.data_vencimento) = %s AND MONTH(ma.data_vencimento) = %s""",
            (academia_id, ano, mes),
        )
        do_mes = cur.fetchall()

        cur.execute(
            # Academia da cobrança (mensalidades.id_academia), como o mês atual.
            """SELECT COALESCE(SUM(ma.valor), 0) AS total
               FROM mensalidade_aluno ma
               JOIN mensalidades mp ON mp.id = ma.mensalidade_id
               WHERE mp.id_academia = %s AND ma.status = 'pago'
                 AND YEAR(ma.data_vencimento) = %s AND MONTH(ma.data_vencimento) = %s""",
            (academia_id, ant_ano, ant_mes),
        )
        receita_anterior = float((cur.fetchone() or {}).get("total") or 0)

        cur.execute(
            f"""SELECT a.id, a.nome, g.faixa
               FROM alunos a
               {_join_faixa()}
               WHERE a.id_academia = %s AND COALESCE(a.ativo, 1) = 1""",
            (academia_id,),
        )
        alunos_ativos = cur.fetchall()
    finally:
        conn.close()

    receita_mes = 0.0
    pagos = 0
    pendencias = []
    # Adimplência olha só o que JÁ VENCEU: quem tem mensalidade para o dia 10 e
    # hoje é dia 5 não está devendo nada. Antes o painel contava todo pendente
    # como inadimplente e a "adimplência" era só a taxa de arrecadação do mês.
    hoje_ref = date.today()
    vencidas = pagas_vencidas = 0
    # Isenta (bolsa integral, valor final R$ 0) não é cobrança: contava como
    # "paga" e inflava a adimplência — 91 delas no sistema. Fica à parte.
    isentas = 0
    cobradas = []
    for r in do_mes:
        efetivo = (_status_efetivo(r.get("status"), r.get("data_vencimento"),
                                   r.get("status_pagamento")) or "").lower()
        valor = float(r.get("valor") or 0)
        if valor <= 0 and efetivo == "pago":
            isentas += 1
            continue
        cobradas.append(r)
        venc = r.get("data_vencimento")
        if venc is not None and hasattr(venc, "year") and venc <= hoje_ref:
            vencidas += 1
            if efetivo == "pago":
                pagas_vencidas += 1
        if efetivo == "pago":
            receita_mes += valor
            pagos += 1
        else:
            pendencias.append({
                "id": r.get("id"),
                "aluno_id": r.get("aluno_id"),
                "nome": r.get("aluno_nome"),
                "telefone": r.get("aluno_telefone"),
                "faixa": r.get("faixa"),
                "graduacao": r.get("graduacao"),
                "valor": valor,
                "vencimento": r.get("data_vencimento"),
                "status": "Atrasado" if efetivo == "atrasado" else "Pendente",
            })

    total_cobrado = len(cobradas)
    taxa = round((pagos / total_cobrado) * 100) if total_cobrado else 0
    adimplencia = round((pagas_vencidas / vencidas) * 100) if vencidas else 100

    # Receita que não vem de mensalidade — matrícula, cobrança avulsa, lançamento
    # manual. O painel somava só mensalidades e chamava o resultado de "receita
    # do mês": uma matrícula paga não aparecia em lugar nenhum.
    receita_outras = 0.0
    outras_por_categoria = []
    try:
        conn2 = get_db_connection()
        cur2 = conn2.cursor(dictionary=True)
        try:
            cur2.execute(
                """SELECT COALESCE(NULLIF(categoria, ''), 'Outras') AS cat,
                          COALESCE(SUM(valor), 0) AS total
                   FROM receitas
                   WHERE id_academia = %s AND YEAR(data) = %s AND MONTH(data) = %s
                     AND COALESCE(cancelada, 0) = 0
                     AND id_mensalidade_aluno IS NULL
                   GROUP BY cat ORDER BY total DESC""",
                (academia_id, ano, mes),
            )
            for linha in cur2.fetchall() or []:
                valor_cat = float(linha["total"] or 0)
                if valor_cat:
                    receita_outras += valor_cat
                    outras_por_categoria.append({"cat": linha["cat"], "total": valor_cat})
        finally:
            cur2.close()
            conn2.close()
    except Exception:
        receita_outras = 0.0
        outras_por_categoria = []

    # Receita potencial: soma do que foi cobrado no mês (pago + em aberto).
    receita_potencial = sum(float(r.get("valor") or 0) for r in do_mes)

    faixas = {}
    for a in alunos_ativos:
        nome_faixa = a.get("faixa") or "Sem graduação"
        faixas[nome_faixa] = faixas.get(nome_faixa, 0) + 1
    faixas_ord = sorted(faixas.items(), key=lambda kv: (-kv[1], kv[0]))
    total_ativos = len(alunos_ativos) or 1

    esperada = sorted(
        ({"nome": (r.get("aluno_nome") or "").split(" ")[0], "valor": float(r.get("valor") or 0)}
         for r in do_mes),
        key=lambda x: -x["valor"],
    )[:12]

    # Filtros aplicados só à lista de pendências: os números do topo continuam
    # retratando o mês inteiro.
    pendencias_total = len(pendencias)
    inadimplentes = sum(1 for p in pendencias if p["status"] == "Atrasado")
    a_vencer = pendencias_total - inadimplentes
    if situacao:
        pendencias = [p for p in pendencias if p["status"].lower() == situacao]
    if busca:
        alvo = busca.lower()
        pendencias = [p for p in pendencias if alvo in (p["nome"] or "").lower()]

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="dashboard",
        busca=busca,
        situacao=situacao,
        pendencias_total=pendencias_total,
        inadimplentes=inadimplentes,
        a_vencer=a_vencer,
        adimplencia=adimplencia,
        isentas=isentas,
        arrecadacao=taxa,
        ano=ano, mes=mes,
        mes_label=fmt_mes(ano, mes),
        mes_chave=f"{ano:04d}-{mes:02d}",
        meses=_meses_disponiveis(date.today().year, date.today().month, 6),
        # Passo a passo pelos meses, sem depender da lista de competências.
        mes_anterior_chave=f"{ant_ano:04d}-{ant_mes:02d}",
        mes_proximo_chave=(f"{ano + 1:04d}-01" if mes == 12 else f"{ano:04d}-{mes + 1:02d}"),
        receita_mes=receita_mes,
        receita_outras=receita_outras,
        outras_por_categoria=outras_por_categoria,
        receita_total=receita_mes + receita_outras,
        receita_anterior=receita_anterior,
        receita_potencial=receita_potencial,
        taxa=taxa,
        pagos=pagos,
        total_cobrado=total_cobrado,
        alunos_ativos=len(alunos_ativos),
        pendencias=sorted(pendencias, key=lambda p: -p["valor"]),
        faixas=faixas_ord,
        total_ativos=total_ativos,
        esperada=esperada,
    )
    return render_template("financeiro/painel/dashboard.html", **ctx)


# =====================================================================
# Formas de pagamento
# =====================================================================
FORMAS_PADRAO = ["Dinheiro", "PIX", "Cartão de crédito", "Cartão de débito", "Boleto"]


# =====================================================================
# Gerar cobranças
# =====================================================================
def _valor_com_desconto(valor, desconto):
    """Aplica o desconto (percentual ou valor fixo). Nunca devolve negativo."""
    v = Decimal(str(valor or 0))
    if not desconto:
        return v
    d = Decimal(str(desconto.get("valor") or 0))
    if (desconto.get("tipo") or "").lower() == "percentual":
        v = v - (v * d / Decimal("100"))
    else:
        v = v - d
    return max(Decimal("0"), v.quantize(Decimal("0.01")))


def _desconto_do_aluno(aluno_id, academia_id, valor, vencimento):
    """Desconto por vínculo (aluno_desconto) vigente na data do vencimento.

    Reaproveita o cálculo oficial do financeiro, para a cobrança gerada aqui bater
    com o valor que as outras telas mostram. Retorna (valor_final, id_desconto).
    """
    try:
        from blueprints.financeiro.routes import _valor_com_desconto as _calc
        _vi, _vd, vf, _nome = _calc(
            {"valor": valor, "data_vencimento": vencimento}, aluno_id, academia_id
        )
        if vf is not None and Decimal(str(vf)) < Decimal(str(valor)):
            # O helper não devolve o id; busca o vínculo vigente para gravar na linha.
            conn = get_db_connection()
            cur = conn.cursor(dictionary=True)
            try:
                cur.execute(
                    """SELECT d.id FROM aluno_desconto ad
                       JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
                       WHERE ad.aluno_id=%s AND ad.ativo=1 AND d.id_academia=%s
                         AND (ad.data_inicio IS NULL OR ad.data_inicio <= %s)
                         AND (ad.data_fim IS NULL OR ad.data_fim >= %s)
                       LIMIT 1""",
                    (aluno_id, academia_id, vencimento, vencimento),
                )
                row = cur.fetchone()
            finally:
                cur.close(); conn.close()
            return Decimal(str(vf)).quantize(Decimal("0.01")), (row or {}).get("id")
    except Exception:
        pass
    return Decimal(str(valor)), None


@bp_financeiro_painel.route("/cobrancas")
@login_required
def cobrancas():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()
    filtro = (request.args.get("filtro") or "Todos")

    # Contexto de modalidade: a lista do mês acompanha o recorte escolhido no
    # topo. Cobrança avulsa não tem plano e por isso não entra no recorte.
    try:
        from utils.multimodalidade import filtro_cobrancas_sql
        _trecho_mod, _params_mod = filtro_cobrancas_sql("ma", academia_id)
    except Exception:
        _trecho_mod, _params_mod = "", ()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT ma.id, ma.valor, ma.valor_original, ma.status, ma.status_pagamento,
                      ma.data_vencimento, ma.criado_em, ma.id_desconto,
                      a.id AS aluno_id, a.nome AS aluno_nome, g.faixa,
                      d.nome AS desconto_nome, d.tipo AS desconto_tipo, d.valor AS desconto_valor
               FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               {join_faixa}
               LEFT JOIN descontos d ON d.id = ma.id_desconto
               WHERE a.id_academia = %s
                 AND YEAR(ma.data_vencimento) = %s AND MONTH(ma.data_vencimento) = %s
                 {trecho_modalidade}
               ORDER BY a.nome""".format(join_faixa=_join_faixa(), trecho_modalidade=_trecho_mod),
            (academia_id, ano, mes) + tuple(_params_mod),
        )
        do_mes = cur.fetchall()
        for r in do_mes:
            r["tipo"] = "mensalidade"

        # Cobranças avulsas do mesmo mês entram na lista: sem elas a tela dá a
        # impressão de que a cobrança sumiu (ela só vivia na tela antiga).
        cur.execute(
            f"""SELECT ca.id, ca.valor, ca.status, ca.data_vencimento, ca.descricao,
                      ca.created_at AS criado_em,
                      a.id AS aluno_id, a.nome AS aluno_nome, g.faixa
               FROM cobranca_avulsa ca
               JOIN alunos a ON a.id = ca.aluno_id
               {_join_faixa()}
               WHERE ca.id_academia = %s
                 AND YEAR(ca.data_vencimento) = %s AND MONTH(ca.data_vencimento) = %s
               ORDER BY a.nome""",
            (academia_id, ano, mes),
        )
        avulsas = cur.fetchall()
        for r in avulsas:
            r["tipo"] = "avulsa"
            r["valor_original"] = r["valor"]
            r["status_pagamento"] = None
            r["id_desconto"] = None
        do_mes = sorted(do_mes + avulsas, key=lambda r: (r.get("aluno_nome") or "").lower())

        # Marca o que está dentro de uma cobrança familiar aberta. A baixa de
        # qualquer uma dessas linhas quita o grupo inteiro — o gestor precisa
        # saber disso ANTES de clicar, senão parece que baixou o irmão errado.
        try:
            from utils.cobranca_familia import itens_do_grupo
            cur.execute(
                """SELECT i.origem, i.registro_id, i.grupo_id, g.valor_total
                   FROM cobranca_grupo_item i
                   JOIN cobranca_grupo g ON g.id = i.grupo_id
                   WHERE g.id_academia = %s AND g.status IN ('pendente','atrasado')""",
                (academia_id,))
            por_registro, grupos_vistos = {}, {}
            for r in cur.fetchall() or []:
                por_registro[(r["origem"], r["registro_id"])] = r
            for r in do_mes:
                chave = ("avulsa" if r.get("tipo") == "avulsa" else "mensalidade", r["id"])
                info = por_registro.get(chave)
                if not info:
                    continue
                gid = info["grupo_id"]
                if gid not in grupos_vistos:
                    grupos_vistos[gid] = itens_do_grupo(gid)
                nomes = []
                for it in grupos_vistos[gid]:
                    nome = (it.get("nome") or "").split()[0] if it.get("nome") else None
                    if nome and nome not in nomes:
                        nomes.append(nome)
                r["familia_grupo_id"] = gid
                r["familia_total"] = info["valor_total"]
                r["familia_alunos"] = nomes
        except Exception as e:
            current_app.logger.info("Marcação de cobrança familiar indisponível (%s)", e)

        cur.execute(
            f"""SELECT a.id, a.nome, g.faixa
               FROM alunos a
               {_join_faixa()}
               WHERE a.id_academia = %s AND COALESCE(a.ativo, 1) = 1
               ORDER BY a.nome""",
            (academia_id,),
        )
        ativos = cur.fetchall()

        cur.execute(
            """SELECT id, nome, valor FROM mensalidades
               WHERE id_academia=%s AND COALESCE(ativo,0)=1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome""",
            (academia_id,),
        )
        planos_ativos = filtrar_planos(cur, cur.fetchall(), academia_id)

        cur.execute(
            """SELECT id, nome, tipo, valor FROM descontos
               WHERE id_academia=%s AND COALESCE(ativo,0)=1 ORDER BY nome""",
            (academia_id,),
        )
        descontos_ativos = cur.fetchall()
    finally:
        conn.close()

    # "Sem cobrança" continua olhando só mensalidade: o painel ao lado gera
    # mensalidade do mês, e ter uma avulsa não dispensa o aluno dela.
    ja_tem = {r["aluno_id"] for r in do_mes if r.get("tipo") != "avulsa"}
    sem_cobranca = [a for a in ativos if a["id"] not in ja_tem]

    for r in do_mes:
        efetivo = (_status_efetivo(r.get("status"), r.get("data_vencimento"),
                                   r.get("status_pagamento")) or "").lower()
        if (r.get("status") or "").lower() == "cancelado":
            r["rotulo"] = "Cancelada"
        elif efetivo == "pago":
            r["rotulo"] = "Paga"
        elif efetivo == "atrasado":
            r["rotulo"] = "Atrasado"
        else:
            r["rotulo"] = "Gerada"

    lista = do_mes if filtro == "Todos" else [r for r in do_mes if r["rotulo"] == filtro]
    total = sum(float(r.get("valor") or 0) for r in lista)

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="cobrancas", ano=ano, mes=mes,
        mes_chave=f"{ano:04d}-{mes:02d}", mes_label=fmt_mes(ano, mes),
        # Próximo mês + atual + 2 anteriores. Antes o "+1" travava em 12 e, em
        # dezembro, janeiro do ano seguinte não aparecia. Qualquer outro mês
        # entra pelo seletor de mês da tela.
        meses=_meses_disponiveis(*((date.today().year + 1, 1) if date.today().month == 12
                                   else (date.today().year, date.today().month + 1)), 4),
        lista=lista, filtro=filtro, total=total,
        n_cobrancas=len(do_mes),
        n_pagas=sum(1 for r in do_mes if r["rotulo"] == "Paga"),
        n_geradas=sum(1 for r in do_mes if r["rotulo"] in ("Gerada", "Atrasado")),
        # Soma o que foi cobrado no mês (canceladas de fora: não são a receber).
        total_valor=sum(float(r.get("valor") or 0) for r in do_mes if r["rotulo"] != "Cancelada"),
        sem_cobranca=sem_cobranca,
        planos=planos_ativos, descontos_lista=descontos_ativos,
    )
    return render_template("financeiro/painel/cobrancas.html", **ctx)


@bp_financeiro_painel.route("/cobrancas/gerar", methods=["POST"])
@login_required
def cobrancas_gerar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    mes_chave = (request.form.get("mes") or "").strip()
    try:
        ano, mes = int(mes_chave[:4]), int(mes_chave[5:7])
    except (ValueError, IndexError):
        hoje = date.today()
        ano, mes = hoje.year, hoje.month

    alunos_ids = [int(x) for x in request.form.getlist("aluno_id") if str(x).isdigit()]
    plano_id = request.form.get("plano_id", type=int)
    desconto_id = request.form.get("desconto_id", type=int)
    # O dia é digitado (1 a 31) e encaixado no mês: quem cobra no dia 30 não
    # perdia só fevereiro, perdia sempre — o limite de 28 valia o ano inteiro.
    import calendar as _calendario
    observacao = (request.form.get("observacao") or "").strip() or None

    if not alunos_ids:
        flash("Selecione ao menos um aluno.", "warning")
        return _volta("financeiro_painel.cobrancas", academia_id, mes=f"{ano:04d}-{mes:02d}")
    from blueprints.financeiro.routes import _alunos_fora_da_academia
    if _alunos_fora_da_academia(alunos_ids, academia_id):
        flash("Há aluno selecionado que não é desta academia.", "danger")
        return _volta("financeiro_painel.cobrancas", academia_id, mes=f"{ano:04d}-{mes:02d}")
    if not plano_id:
        flash("Selecione o plano que será cobrado.", "warning")
        return _volta("financeiro_painel.cobrancas", academia_id, mes=f"{ano:04d}-{mes:02d}")

    # "Gerar até": repete a cobrança do mês escolhido até o mês final, no
    # mesmo dia (encaixado em cada mês). No máximo 24 meses de uma vez.
    dia_pedido = request.form.get("dia_vencimento", type=int) or 10
    competencias = [(ano, mes)]
    ate = (request.form.get("ate_mes") or "").strip()
    if len(ate) == 7 and ate[4] == "-":
        try:
            a_fim, m_fim = int(ate[:4]), int(ate[5:7])
        except ValueError:
            a_fim, m_fim = ano, mes
        a, m = ano, mes
        while (a, m) < (a_fim, m_fim) and len(competencias) < 24:
            m += 1
            if m == 13:
                a, m = a + 1, 1
            competencias.append((a, m))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    criadas = 0
    try:
        cur.execute("SELECT id, valor FROM mensalidades WHERE id=%s AND id_academia=%s",
                    (plano_id, academia_id))
        plano = cur.fetchone()
        if not plano:
            flash("Plano inválido para esta academia.", "danger")
            return _volta("financeiro_painel.cobrancas", academia_id, mes=f"{ano:04d}-{mes:02d}")

        desconto = None
        if desconto_id:
            cur.execute("SELECT id, nome, tipo, valor FROM descontos WHERE id=%s AND id_academia=%s",
                        (desconto_id, academia_id))
            desconto = cur.fetchone()

        valor_original = Decimal(str(plano.get("valor") or 0))

        for (ano_c, mes_c), aluno_id in ((c, al) for c in competencias for al in alunos_ids):
            vencimento = date(ano_c, mes_c,
                              min(max(dia_pedido, 1), _calendario.monthrange(ano_c, mes_c)[1]))
            # O desconto escolhido no formulário vale para todos; sem ele, cada
            # aluno ainda pode ter desconto próprio por vínculo (aluno_desconto)
            # — era o que fazia a cobrança sair com o valor cheio.
            if desconto:
                valor_final = _valor_com_desconto(valor_original, desconto)
                desconto_id_linha = desconto.get("id")
            else:
                valor_final, desconto_id_linha = _desconto_do_aluno(
                    aluno_id, academia_id, valor_original, vencimento)
            aplicado = valor_original - valor_final

            # Não duplica: um aluno já cobrado no mês é ignorado. A mensalidade
            # de aula particular não conta — é cobrança à parte da mensalidade
            # da turma, e sem esta exceção ela impediria a do mês de sair.
            cur.execute(
                """SELECT ma.id FROM mensalidade_aluno ma
                   WHERE ma.aluno_id=%s AND ma.status <> 'cancelado'
                     AND YEAR(ma.data_vencimento)=%s AND MONTH(ma.data_vencimento)=%s
                     AND NOT EXISTS (SELECT 1 FROM aula_particular_cobranca apc
                                     WHERE apc.mensalidade_aluno_id = ma.id)""",
                (aluno_id, ano_c, mes_c),
            )
            if cur.fetchone():
                continue
            cur.execute(
                """INSERT INTO mensalidade_aluno
                     (mensalidade_id, aluno_id, data_vencimento, valor, valor_original,
                      desconto_aplicado, id_desconto, status, status_pagamento, observacoes)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, 'pendente', 'pendente', %s)""",
                (plano_id, aluno_id, vencimento, valor_final, valor_original,
                 aplicado, desconto_id_linha, observacao),
            )
            criadas += 1
        conn.commit()
        periodo = (fmt_mes(ano, mes) if len(competencias) == 1
                   else f"{fmt_mes(ano, mes)} a {fmt_mes(*competencias[-1])}")
        if criadas:
            flash(f"{criadas} cobrança(s) gerada(s) para {periodo}.", "success")
        else:
            flash(f"Nenhuma cobrança nova — os alunos selecionados já tinham cobrança em {periodo}.", "warning")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — gerar cobranças: {e}", exc_info=True)
        flash(f"Erro ao gerar as cobranças: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.cobrancas", academia_id, mes=f"{ano:04d}-{mes:02d}")


@bp_financeiro_painel.route("/cobrancas/<int:registro_id>/cancelar", methods=["POST"])
@login_required
def cobrancas_cancelar(registro_id):
    academia_id = _get_academia_id()
    mes_chave = (request.form.get("mes") or "").strip()
    tipo = (request.form.get("tipo") or "mensalidade").strip().lower()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if tipo == "avulsa":
            cur.execute(
                """UPDATE cobranca_avulsa SET status='cancelado'
                   WHERE id=%s AND id_academia=%s AND status <> 'pago'""",
                (registro_id, academia_id),
            )
        else:
            cur.execute(
                """UPDATE mensalidade_aluno ma
                   JOIN alunos a ON a.id = ma.aluno_id
                   SET ma.status='cancelado'
                   WHERE ma.id=%s AND a.id_academia=%s AND ma.status <> 'pago'""",
                (registro_id, academia_id),
            )
        conn.commit()
        flash("Cobrança cancelada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao cancelar: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.cobrancas", academia_id, mes=mes_chave)


# =====================================================================
# Mensalidades (com baixa de pagamento)
# =====================================================================
@bp_financeiro_painel.route("/mensalidades")
@login_required
def mensalidades():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()

    # Aposentada em 28/11/2026: zero uso em duas semanas, e a baixa duplicada
    # da "Por aluno" fazia correções chegarem só numa das telas. Os links que
    # ainda apontam para cá (painel, gerar cobranças) caem na "Por aluno" do
    # mesmo mês. O resto desta função sai quando a remoção for confirmada.
    destino = {"academia_id": academia_id, "mes": mes, "ano": ano}
    if (request.args.get("situacao") or "").strip().lower() == "atrasado":
        destino["status"] = "atrasado"
    return redirect(url_for("financeiro.mensalidades_alunos", **destino))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            f"""SELECT ma.id, ma.aluno_id, ma.valor, ma.valor_pago, ma.status, ma.status_pagamento,
                      ma.data_vencimento, ma.data_pagamento, ma.id_desconto,
                      ma.valor_original, ma.desconto_aplicado,
                      COALESCE(ma.remover_juros, 0) AS remover_juros,
                      a.nome AS aluno_nome, g.faixa, fp.nome AS forma_nome,
                      COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                      COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                      COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia
               FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               JOIN mensalidades m ON m.id = ma.mensalidade_id
               {_join_faixa()}
               LEFT JOIN formas_pagamento fp ON fp.id = ma.id_forma_pagamento
               WHERE a.id_academia = %s AND ma.status <> 'cancelado'
                 AND YEAR(ma.data_vencimento) = %s AND MONTH(ma.data_vencimento) = %s
               ORDER BY a.nome""",
            (academia_id, ano, mes),
        )
        lista = cur.fetchall()

        cur.execute(
            """SELECT id, nome FROM formas_pagamento
               WHERE id_academia=%s AND COALESCE(ativo,1)=1 ORDER BY ordem, nome""",
            (academia_id,),
        )
        formas = cur.fetchall()
    finally:
        conn.close()

    arrecadado = pendente = 0.0
    pagos = atrasados = 0
    for r in lista:
        # Calcula multa/juros e valor final pela mesma rotina da tela clássica,
        # para os dois lugares mostrarem exatamente o mesmo número.
        try:
            _ma_enriquecer_exibicao(r, r.get("aluno_id"), academia_id)
        except Exception:
            r.setdefault("valor_final", float(r.get("valor") or 0))
            r.setdefault("tem_juros", False)
            r.setdefault("multa_val", 0)
            r.setdefault("juros_val", 0)

        efetivo = (r.get("status_efetivo")
                   or _status_efetivo(r.get("status"), r.get("data_vencimento"),
                                      r.get("status_pagamento")) or "").lower()
        r["efetivo"] = efetivo
        r["rotulo"] = {"pago": "Pago", "atrasado": "Atrasado"}.get(efetivo, "Pendente")
        # Em aberto: o encargo projetado para hoje. Já paga: o que foi cobrado
        # de fato na baixa — senão a coluna zera e some o juros que entrou.
        if efetivo == "pago":
            r["acrescimo"] = float(r.get("acrescimo_pago") or 0)
        else:
            r["acrescimo"] = float(r.get("multa_val") or 0) + float(r.get("juros_val") or 0)
        # Juros só é acionável enquanto a mensalidade não foi paga.
        r["pode_juros"] = efetivo != "pago" and bool(r.get("aplicar_juros_multas"))

        valor = float(r.get("valor_final") or r.get("valor") or 0)
        r["valor_exibido"] = valor
        if efetivo == "pago":
            arrecadado += valor
            pagos += 1
        else:
            pendente += valor
            if efetivo == "atrasado":
                atrasados += 1

    total = len(lista)
    taxa = round((pagos / total) * 100) if total else 0

    # Contagem global de atrasados (todos os meses) — é o que o botão dispara.
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT COUNT(*) AS n FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               WHERE a.id_academia = %s AND ma.status IN ('pendente','atrasado')
                 AND ma.data_vencimento IS NOT NULL AND ma.data_vencimento < CURDATE()
                 AND ma.valor > 0""",
            (academia_id,),
        )
        atrasados_geral = int((cur.fetchone() or {}).get("n") or 0)
    except Exception:
        atrasados_geral = atrasados
    finally:
        conn.close()

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="mensalidades", ano=ano, mes=mes,
        mes_chave=f"{ano:04d}-{mes:02d}", mes_label=fmt_mes(ano, mes),
        meses=_meses_disponiveis(date.today().year, date.today().month, 4),
        lista=lista, formas=formas,
        arrecadado=arrecadado, pendente=pendente,
        pagos=pagos, total=total, taxa=taxa,
        atrasados=atrasados, atrasados_geral=atrasados_geral,
    )
    return render_template("financeiro/painel/mensalidades.html", **ctx)


def _voltar_da_baixa(academia_id, mes_chave):
    """Destino depois da baixa — o mesmo no sucesso e no erro.

    A baixa é feita da lista de pendências do dashboard e da ficha do aluno;
    em cada caso a volta é para lá, senão o gestor perde a tela em que estava.
    Antes o caminho de erro devolvia sempre para o painel, o que fazia a falha
    parecer "sumiço" da tela em vez de um aviso.
    """
    voltar = request.form.get("voltar")
    if voltar == "ficha":
        aluno_id = request.form.get("aluno_id", type=int)
        if aluno_id:
            return redirect(url_for("alunos.ficha_aluno", aluno_id=aluno_id))
    if voltar and voltar.startswith("/") and "//" not in voltar:
        return redirect(voltar)
    destino = ("financeiro_painel.dashboard"
               if voltar == "dashboard"
               else "financeiro_painel.mensalidades")
    return _volta(destino, academia_id, mes=mes_chave)


@bp_financeiro_painel.route("/mensalidades/<int:registro_id>/pagar", methods=["POST"])
@login_required
def mensalidades_pagar(registro_id):
    """Dá baixa reaproveitando a rotina oficial (juros, desconto e receita)."""
    # A baixa é feita de três lugares (painel, dashboard e ficha do aluno) e a
    # ficha pode ser de um aluno de outra academia da mesma gestão. Validar
    # contra a academia ATIVA na sessão fazia a baixa falhar em silêncio: o
    # registro existia, mas não "nesta academia". O que vale é a academia do
    # próprio registro, desde que esteja entre as que o usuário administra.
    from blueprints.financeiro.routes import _get_academias_ids

    academia_id = request.form.get("academia_id", type=int) or _get_academia_id()
    ids_permitidos = _get_academias_ids() or []
    if academia_id and ids_permitidos and academia_id not in ids_permitidos:
        academia_id = _get_academia_id()
    mes_chave = (request.form.get("mes") or "").strip()
    id_forma = request.form.get("id_forma_pagamento", type=int)
    # Opções do modal: data efetiva, cancelar juros/multa, desconto (cadastrado/avulso).
    _data_pag = (request.form.get("data_pagamento") or "").strip() or None
    _rem_juros = str(request.form.get("remover_juros_manual") or "").strip().lower() in ("1", "on", "true")
    _desc_id = request.form.get("desconto_id_pagamento", type=int)
    _desc_tipo = (request.form.get("desconto_manual_tipo") or "").strip() or None
    _desc_valor = (request.form.get("desconto_manual_valor") or "").strip() or None

    # Cobrança familiar: um pagamento cobre as mensalidades de todos os irmãos,
    # então a baixa vale para o grupo inteiro (mesmo caminho do webhook).
    from blueprints.financeiro.routes import _quitar_familia_se_grupo, _data_do_form
    _fam = _quitar_familia_se_grupo(registro_id, _data_do_form(_data_pag))
    if _fam:
        flash(f"Cobrança da família quitada: {_fam['n']} mensalidade"
              f"{'s' if _fam['n'] != 1 else ''} baixada"
              f"{'s' if _fam['n'] != 1 else ''} de uma vez.", "success")
        return _voltar_da_baixa(academia_id, mes_chave)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if ids_permitidos:
            ph = ",".join(["%s"] * len(ids_permitidos))
            cur.execute(
                f"""SELECT ma.id, a.id_academia FROM mensalidade_aluno ma
                    JOIN alunos a ON a.id = ma.aluno_id
                    WHERE ma.id = %s AND a.id_academia IN ({ph})""",
                (registro_id,) + tuple(ids_permitidos),
            )
        else:
            cur.execute(
                """SELECT ma.id, a.id_academia FROM mensalidade_aluno ma
                   JOIN alunos a ON a.id = ma.aluno_id
                   WHERE ma.id = %s AND a.id_academia = %s""",
                (registro_id, academia_id),
            )
        _reg = cur.fetchone()
        if not _reg:
            flash("Mensalidade não encontrada ou fora das suas academias.", "danger")
            return _voltar_da_baixa(academia_id, mes_chave)
        # A receita tem de ser lançada na academia do aluno, não na da sessão.
        academia_id = _reg.get("id_academia") or academia_id

        ok = _registrar_pagamento_e_receita(
            conn, cur, "mensalidade_aluno", registro_id, academia_id, id_forma,
            data_pagamento=_data_pag, remover_juros=_rem_juros,
            desconto_id=_desc_id, desconto_tipo=_desc_tipo, desconto_valor=_desc_valor,
        )
        if ok:
            conn.commit()
            # Confirmação no WhatsApp — os demais caminhos de baixa já fazem isso;
            # sem esta chamada o aluno não era avisado ao pagar pelo painel.
            avisado = False
            try:
                from utils.whatsapp_lembretes import enviar_confirmacao_pagamento
                avisado = enviar_confirmacao_pagamento(registro_id, "mensalidade_aluno")
            except Exception as e:
                current_app.logger.warning(
                    f"Painel financeiro — confirmação WhatsApp da mensalidade {registro_id}: {e}")
            flash("Pagamento registrado e receita lançada."
                  + (" Confirmação enviada no WhatsApp." if avisado else ""), "success")
        else:
            conn.rollback()
            flash("Não foi possível registrar o pagamento desta mensalidade.", "danger")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — baixa mensalidade {registro_id}: {e}",
                                 exc_info=True)
        flash(f"Erro ao registrar o pagamento: {e}", "danger")
    finally:
        conn.close()
    # A baixa também é feita da lista de pendências do dashboard e da ficha do
    # aluno; em cada caso a volta é para lá, senão o gestor perde a tela em que
    # estava.
    return _voltar_da_baixa(academia_id, mes_chave)


@bp_financeiro_painel.route("/mensalidades/notificar-atrasados", methods=["POST"])
@login_required
def mensalidades_notificar_atrasados():
    """Um clique: dispara o lembrete de WhatsApp para TODOS os atrasados.

    Ignora o interruptor da automação diária — aqui a ação é explícita do gestor.
    Cada lembrete gera o link de pagamento se ainda não houver (ver
    `whatsapp_lembretes.garantir_cobranca_online`).
    """
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    mes_chave = (request.form.get("mes") or "").strip()
    # De onde veio o clique. O painel da academia também dispara isto, e cair
    # na tela de mensalidades depois de cobrar faz o gestor perder o lugar.
    voltar = (request.form.get("voltar") or "").strip()

    def _fim(**kw):
        if voltar.startswith("/") and not voltar.startswith("//"):
            return redirect(voltar)
        return _volta("financeiro_painel.mensalidades", academia_id, **kw)

    from utils import whatsapp as wpp
    from utils import whatsapp_lembretes as lem

    if not wpp.disponivel():
        flash("O serviço de WhatsApp está fora do ar — nenhuma mensagem foi enviada.", "danger")
        return _fim(mes=mes_chave)
    if not wpp.conectado(academia_id):
        flash("O WhatsApp desta academia não está conectado. Leia o QR Code em "
              "Academia → WhatsApp e tente de novo.", "warning")
        return _fim(mes=mes_chave)

    r = lem.enviar_lote(academia_id, somente_ativadas=False, somente_atrasadas=True)

    if not r.get("total"):
        flash("Nenhuma mensalidade em atraso para notificar.", "success")
    else:
        partes = [f"{r.get('enviados', 0)} de {r['total']} lembrete(s) enviado(s)"]
        if r.get("sem_telefone"):
            partes.append(f"{r['sem_telefone']} sem telefone")
        if r.get("falhas"):
            partes.append(f"{r['falhas']} falha(s)")
        if r.get("desativado"):
            partes.append(f"{r['desativado']} com modelo desativado")
        flash(" · ".join(partes) + ".", "success" if r.get("enviados") else "warning")
    return _fim(mes=mes_chave)


@bp_financeiro_painel.route("/mensalidades/atualizar-links", methods=["POST"])
@login_required
def mensalidades_atualizar_links():
    """Reemite a cobrança online das mensalidades em aberto do mês.

    Serve para consertar links antigos: o endereço e o valor com desconto ficam
    congelados na URL do gateway no momento da emissão, então cobranças geradas
    antes de uma correção continuam mostrando os dados velhos ao pagador.
    """
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()
    mes_chave = f"{ano:04d}-{mes:02d}"

    from utils import whatsapp_lembretes as lem

    cfg = _gateway_config_academia(academia_id)
    if not _gateway_ativo(cfg):
        flash("Nenhum gateway de cobrança online ativo nesta academia.", "warning")
        return _volta("financeiro_painel.mensalidades", academia_id, mes=mes_chave)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT ma.id, ma.aluno_id, ma.valor, ma.valor_original, ma.desconto_aplicado,
                      ma.id_desconto, ma.data_vencimento,
                      ma.asaas_boleto_url, ma.cora_boleto_url, ma.inter_boleto_url
               FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               WHERE a.id_academia=%s AND ma.status IN ('pendente','atrasado')
                 AND ma.valor > 0
                 AND YEAR(ma.data_vencimento)=%s AND MONTH(ma.data_vencimento)=%s""",
            (academia_id, ano, mes),
        )
        alvos = cur.fetchall()
    finally:
        conn.close()

    refeitos = falhas = 0
    for row in alvos:
        antes = lem._link_gateway(row)
        novo = lem.garantir_cobranca_online(dict(row), academia_id, forcar=True)
        if lem._link_gateway(novo) and lem._link_gateway(novo) != antes:
            refeitos += 1
        else:
            falhas += 1

    if not alvos:
        flash(f"Nenhuma mensalidade em aberto em {fmt_mes(ano, mes)}.", "success")
    elif refeitos:
        msg = f"{refeitos} link(s) atualizado(s) com o valor e o endereço corretos."
        if falhas:
            msg += f" {falhas} não puderam ser refeitos (veja o log)."
        flash(msg, "success" if not falhas else "warning")
    else:
        flash("Nenhum link pôde ser atualizado — confira as credenciais do gateway.", "danger")
    return _volta("financeiro_painel.mensalidades", academia_id, mes=mes_chave)


@bp_financeiro_painel.route("/mensalidades/<int:registro_id>/juros", methods=["POST"])
@login_required
def mensalidades_juros(registro_id):
    """Liga/desliga a cobrança de juros e multa de uma mensalidade.

    O clássico só sabia remover; aqui o gestor também consegue reaplicar, caso
    tenha isentado por engano.
    """
    # Mesma correção da baixa: vale qualquer academia sob gestão do usuário, não
    # só a ativa na sessão — a ficha do aluno pode ser de outra.
    from blueprints.financeiro.routes import _get_academias_ids

    academia_id = request.form.get("academia_id", type=int) or _get_academia_id()
    ids_permitidos = _get_academias_ids() or []
    if academia_id and ids_permitidos and academia_id not in ids_permitidos:
        academia_id = _get_academia_id()
    mes_chave = (request.form.get("mes") or "").strip()
    remover = (request.form.get("acao") or "remover") == "remover"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if ids_permitidos:
            ph = ",".join(["%s"] * len(ids_permitidos))
            cur.execute(
                f"""SELECT ma.id FROM mensalidade_aluno ma
                    JOIN alunos a ON a.id = ma.aluno_id
                    WHERE ma.id = %s AND a.id_academia IN ({ph})
                      AND ma.status IN ('pendente','atrasado','aguardando_confirmacao')""",
                (registro_id,) + tuple(ids_permitidos),
            )
        else:
            cur.execute(
                """SELECT ma.id FROM mensalidade_aluno ma
                   JOIN alunos a ON a.id = ma.aluno_id
                   WHERE ma.id=%s AND a.id_academia=%s
                     AND ma.status IN ('pendente','atrasado','aguardando_confirmacao')""",
                (registro_id, academia_id),
            )
        if not cur.fetchone():
            flash("Mensalidade não encontrada, fora das suas academias, ou já paga.", "warning")
            return _voltar_da_baixa(academia_id, mes_chave)

        cur.execute("UPDATE mensalidade_aluno SET remover_juros=%s WHERE id=%s",
                    (1 if remover else 0, registro_id))
        conn.commit()
        flash("Juros e multa removidos desta mensalidade." if remover
              else "Juros e multa voltaram a ser cobrados nesta mensalidade.", "success")
    except Exception as e:
        conn.rollback()
        if "Unknown column 'remover_juros'" in str(e):
            flash("Recurso indisponível: falta rodar a migration "
                  "add_mensalidade_aluno_remover_juros.sql.", "warning")
        else:
            current_app.logger.error(f"Painel financeiro — juros {registro_id}: {e}", exc_info=True)
            flash(f"Erro ao alterar os juros: {e}", "danger")
    finally:
        conn.close()
    # Chamada também da lista por aluno: sem isto a volta descartava o filtro.
    return _voltar_da_baixa(academia_id, mes_chave)


# =====================================================================
# Histórico de pagamentos
# =====================================================================
@bp_financeiro_painel.route("/historico")
@login_required
def historico():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    f_status = request.args.get("status") or "Todos"
    f_forma = request.args.get("forma") or "Todos"
    f_mes = request.args.get("mes") or "Todos"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT ma.id, ma.valor, ma.status, ma.status_pagamento, ma.data_vencimento,
                      ma.data_pagamento, a.nome AS aluno_nome, fp.nome AS forma_nome
               FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               LEFT JOIN formas_pagamento fp ON fp.id = ma.id_forma_pagamento
               WHERE a.id_academia = %s AND ma.status <> 'cancelado'
                 AND ma.data_vencimento >= DATE_SUB(CURDATE(), INTERVAL 12 MONTH)
               ORDER BY ma.data_vencimento DESC, a.nome""",
            (academia_id,),
        )
        registros = cur.fetchall()
    finally:
        conn.close()

    meses = []
    for r in registros:
        venc = r.get("data_vencimento")
        chave = f"{venc.year:04d}-{venc.month:02d}" if venc else "—"
        r["mes_chave"] = chave
        r["mes_label"] = fmt_mes(venc.year, venc.month) if venc else "—"
        if chave not in meses and chave != "—":
            meses.append(chave)
        efetivo = (_status_efetivo(r.get("status"), venc, r.get("status_pagamento")) or "").lower()
        r["rotulo"] = {"pago": "Pago", "atrasado": "Atrasado"}.get(efetivo, "Pendente")

    formas_usadas = sorted({r["forma_nome"] for r in registros if r.get("forma_nome")})

    # Forma e competência recortam o conjunto; a situação vira aba, e o número
    # de cada aba conta esse recorte — senão o contador da aba muda quando ela
    # é clicada e deixa de valer.
    recorte = registros
    if f_forma != "Todos":
        recorte = [r for r in recorte if (r.get("forma_nome") or "") == f_forma]
    if f_mes != "Todos":
        recorte = [r for r in recorte if r["mes_chave"] == f_mes]

    contagens = {"Todos": len(recorte), "Pago": 0, "Pendente": 0, "Atrasado": 0}
    for r in recorte:
        contagens[r["rotulo"]] = contagens.get(r["rotulo"], 0) + 1

    lista = recorte
    if f_status != "Todos":
        lista = [r for r in lista if r["rotulo"] == f_status]

    total_pago = sum(float(r["valor"] or 0) for r in lista if r["rotulo"] == "Pago")
    por_forma = []
    for f in formas_usadas:
        soma = sum(float(r["valor"] or 0) for r in lista
                   if r["rotulo"] == "Pago" and r.get("forma_nome") == f)
        if soma:
            por_forma.append({"nome": f, "total": soma})

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="historico", lista=lista,
        f_status=f_status, f_forma=f_forma, f_mes=f_mes,
        meses=[{"chave": m, "label": fmt_mes(int(m[:4]), int(m[5:]))} for m in meses],
        formas_usadas=formas_usadas,
        total_pago=total_pago, por_forma=por_forma, contagens=contagens,
    )
    return render_template("financeiro/painel/historico.html", **ctx)


# =====================================================================
# Contas financeiras, extrato e configuração do controle
# =====================================================================
# Estas três telas são a parte visível do razão criado em
# utils/financeiro_core.py: onde o dinheiro está, o que entrou e saiu de cada
# conta, e em que nível o controle está ligado.
from utils import financeiro_core as fin
from utils.financeiro_diagnostico import diagnosticar
from utils.financeiro_migracao import migrar_academia


# Rotas de painel_cadastros.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de painel.py.
from .painel_cadastros import (  # noqa: E402,F401
    descontos, descontos_alternar, descontos_excluir, descontos_salvar, formas,
    formas_alternar, formas_excluir, formas_padrao, formas_salvar, planos, planos_alternar,
    planos_excluir, planos_salvar,
)


# Rotas de painel_contas.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de painel.py.
from .painel_contas import (  # noqa: E402,F401
    _mes_ref_form, _pode_gerir_financeiro, conferencia, contas, contas_nova,
    contas_transferir, contas_vincular_forma, controle, exportar_contador, extrato,
    extrato_reatribuir, fechamento, fluxo, permissoes, receita_forma,
)


# Rotas de painel_familias_regua.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de painel.py.
from .painel_familias_regua import (  # noqa: E402,F401
    _alunos_do_formulario, _da_academia, _etapas_do_form, _familias_view, _formas_ativas,
    alunos, contratos, contratos_salvar, contratos_status, familias, familias_ativar,
    familias_baixar, familias_desativar, familias_gerar_link, familias_montar, monitor,
    regua, regua_salvar, regua_suspensao,
)
