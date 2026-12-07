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
# Alunos
# =====================================================================
@bp_financeiro_painel.route("/alunos")
@login_required
def alunos():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    busca = (request.args.get("q") or "").strip()
    ordem = (request.args.get("ordem") or "nome").lower()
    if ordem not in ("nome", "faixa", "mensalidade", "ingresso"):
        ordem = "nome"
    ver_inativos = request.args.get("inativos") == "1"
    sel = request.args.get("sel", type=int)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            f"""SELECT a.id, a.nome, a.email, a.telefone, a.tel_celular, a.data_matricula,
                      COALESCE(a.ativo, 1) AS ativo, g.faixa,
                      (SELECT ma.valor FROM mensalidade_aluno ma
                        WHERE ma.aluno_id = a.id AND ma.status <> 'cancelado'
                        ORDER BY ma.data_vencimento DESC LIMIT 1) AS mensalidade
               FROM alunos a
               {_join_faixa()}
               WHERE a.id_academia = %s""",
            (academia_id,),
        )
        todos = cur.fetchall()
    finally:
        conn.close()

    ativos = [a for a in todos if a.get("ativo")]
    inativos = [a for a in todos if not a.get("ativo")]

    lista = todos if ver_inativos else ativos
    if busca:
        alvo = busca.lower()
        lista = [a for a in lista
                 if alvo in (a.get("nome") or "").lower()
                 or alvo in (a.get("faixa") or "").lower()]

    if ordem == "mensalidade":
        lista.sort(key=lambda a: -float(a.get("mensalidade") or 0))
    elif ordem == "faixa":
        lista.sort(key=lambda a: (a.get("faixa") or "zzz"))
    elif ordem == "ingresso":
        lista.sort(key=lambda a: (a.get("data_matricula") or date.min), reverse=True)
    else:
        lista.sort(key=lambda a: (a.get("nome") or "").lower())

    selecionado = next((a for a in todos if a["id"] == sel), None) if sel else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="alunos",
        lista=lista, n_ativos=len(ativos), n_inativos=len(inativos),
        busca=busca, ordem=ordem, ver_inativos=ver_inativos,
        selecionado=selecionado,
    )
    return render_template("financeiro/painel/alunos.html", **ctx)


# =====================================================================
# Planos de mensalidade  (tabela `mensalidades`)
# =====================================================================
@bp_financeiro_painel.route("/planos")
@login_required
def planos():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    editar = request.args.get("editar", type=int)
    novo = request.args.get("novo") == "1"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, nome, descricao, valor, COALESCE(ativo, 0) AS ativo, criado_em,
                      COALESCE(aplicar_juros_multas, 0) AS aplicar_juros_multas,
                      COALESCE(percentual_multa_mes, 2) AS percentual_multa_mes,
                      COALESCE(percentual_juros_dia, 0.0333) AS percentual_juros_dia,
                      COALESCE(periodicidade, 'mensal') AS periodicidade
               FROM mensalidades WHERE id_academia = %s ORDER BY ativo DESC, nome""",
            (academia_id,),
        )
        lista = cur.fetchall()
        # Modalidades de cada plano e a divisão do valor (PM-01).
        from utils import planos_modalidade as pmod
        pmod.anotar(cur, lista)
        cur.execute("""SELECT m.id, m.nome, m.cor FROM modalidade m
                       JOIN academia_modalidades am ON am.modalidade_id = m.id
                       WHERE am.academia_id = %s AND m.ativo = 1 ORDER BY m.nome""", (academia_id,))
        modalidades_academia = cur.fetchall()
    finally:
        conn.close()

    pendencias = {
        "sem_modalidade": [p for p in lista if p["ativo"] and not p["modalidades_plano"]],
        "sem_divisao": [p for p in lista if p["ativo"] and p["modalidades_plano"] and not p["rateio_ok"]],
    }
    # Filtro: o da tela, ou a modalidade em foco no topo do sistema.
    from utils.multimodalidade import contexto_id
    filtro_mod = request.args.get("modalidade", type=int)
    if filtro_mod is None and "modalidade" not in request.args:
        filtro_mod = contexto_id(academia_id)
    lista_completa = lista
    if filtro_mod:
        lista = [p for p in lista if not p["modalidades_plano"] or any(m["id"] == filtro_mod for m in p["modalidades_plano"])]

    em_edicao = next((p for p in lista_completa if p["id"] == editar), None) if editar else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="planos", lista=lista, modalidades_academia=modalidades_academia,
        pendencias=pendencias, filtro_mod=filtro_mod,
        n_ativos=sum(1 for p in lista if p["ativo"]),
        n_inativos=sum(1 for p in lista if not p["ativo"]),
        mostrar_form=bool(novo or em_edicao), em_edicao=em_edicao,
    )
    return render_template("financeiro/painel/planos.html", **ctx)


@bp_financeiro_painel.route("/planos/salvar", methods=["POST"])
@login_required
def planos_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    plano_id = request.form.get("id", type=int)
    nome = (request.form.get("nome") or "").strip()
    descricao = (request.form.get("descricao") or "").strip()
    valor = _dec(request.form.get("valor"))
    # O select manda "1"/"0"; "ativo" fica como padrão de quem vier sem o campo.
    ativo = 0 if str(request.form.get("ativo") or "ativo") in ("0", "inativo") else 1
    aplicar_juros = 1 if str(request.form.get("aplicar_juros_multas") or "0") == "1" else 0
    pct_multa = _dec(request.form.get("percentual_multa_mes"), "2") if aplicar_juros else Decimal("2")
    pct_juros_dia = _dec(request.form.get("percentual_juros_dia"), "0.0333") if aplicar_juros else Decimal("0.0333")
    periodicidade = "diaria" if request.form.get("periodicidade") == "diaria" else "mensal"

    if not nome or valor <= 0:
        flash("Informe o nome do plano e um valor maior que zero.", "danger")
        return _volta("financeiro_painel.planos", academia_id, novo=1)

    # Modalidades do plano e a parte de cada uma no valor (obrigatória no combo).
    from utils import planos_modalidade as pmod
    _c = get_db_connection(); _k = _c.cursor(dictionary=True)
    try:
        _k.execute("""SELECT m.id, m.nome FROM modalidade m JOIN academia_modalidades am ON am.modalidade_id = m.id
                      WHERE am.academia_id = %s AND m.ativo = 1""", (academia_id,))
        mods_academia = _k.fetchall()
    finally:
        _k.close(); _c.close()
    linhas_mod, erros_mod = pmod.ler_form(request.form, mods_academia, valor)
    if erros_mod:
        for e in erros_mod:
            flash(e, "danger")
        return (_volta("financeiro_painel.planos", academia_id, editar=plano_id) if plano_id
                else _volta("financeiro_painel.planos", academia_id, novo=1))

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if plano_id:
            cur.execute(
                """UPDATE mensalidades SET nome=%s, descricao=%s, valor=%s, ativo=%s,
                          aplicar_juros_multas=%s, percentual_multa_mes=%s, percentual_juros_dia=%s,
                          periodicidade=%s
                   WHERE id=%s AND id_academia=%s""",
                (nome, descricao, valor, ativo, aplicar_juros, pct_multa, pct_juros_dia,
                 periodicidade, plano_id, academia_id),
            )
            cur.execute("SELECT 1 FROM mensalidades WHERE id = %s AND id_academia = %s",
                        (plano_id, academia_id))
            if cur.fetchone():
                pmod.gravar(cur, plano_id, linhas_mod)
            flash("Plano atualizado.", "success")
        else:
            cur.execute(
                """INSERT INTO mensalidades (nome, descricao, valor, id_academia, ativo,
                                            aplicar_juros_multas, percentual_multa_mes, percentual_juros_dia,
                                            periodicidade)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (nome, descricao, valor, academia_id, ativo,
                 aplicar_juros, pct_multa, pct_juros_dia, periodicidade),
            )
            pmod.gravar(cur, cur.lastrowid, linhas_mod)
            flash("Plano cadastrado.", "success")
        conn.commit()
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — salvar plano: {e}", exc_info=True)
        flash(f"Não foi possível salvar o plano: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.planos", academia_id)


@bp_financeiro_painel.route("/planos/<int:plano_id>/alternar", methods=["POST"])
@login_required
def planos_alternar(plano_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE mensalidades SET ativo = IF(COALESCE(ativo,0)=1, 0, 1)
               WHERE id=%s AND id_academia=%s""",
            (plano_id, academia_id),
        )
        conn.commit()
        flash("Situação do plano alterada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao alterar o plano: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.planos", academia_id)


@bp_financeiro_painel.route("/planos/<int:plano_id>/excluir", methods=["POST"])
@login_required
def planos_excluir(plano_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT COUNT(*) AS n FROM mensalidade_aluno WHERE mensalidade_id=%s", (plano_id,))
        if (cur.fetchone() or {}).get("n"):
            # Plano com histórico não é apagado — vira inativo, preservando as cobranças.
            cur.execute("UPDATE mensalidades SET ativo=0 WHERE id=%s AND id_academia=%s",
                        (plano_id, academia_id))
            conn.commit()
            flash("O plano tem mensalidades lançadas, então foi desativado em vez de excluído.", "warning")
        else:
            cur.execute("DELETE FROM mensalidades WHERE id=%s AND id_academia=%s",
                        (plano_id, academia_id))
            conn.commit()
            flash("Plano excluído.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao excluir o plano: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.planos", academia_id)


# =====================================================================
# Descontos
# =====================================================================
@bp_financeiro_painel.route("/descontos")
@login_required
def descontos():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    editar = request.args.get("editar", type=int)
    novo = request.args.get("novo") == "1"
    filtro = (request.args.get("filtro") or "todos").lower()
    if filtro not in ("todos", "ativo", "inativo"):
        filtro = "todos"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, nome, descricao, tipo, valor, COALESCE(ativo,0) AS ativo, criado_em,
                      COALESCE(aplicar_apenas_pagamento_em_dia, 1) AS aplicar_apenas_pagamento_em_dia
               FROM descontos WHERE id_academia = %s ORDER BY ativo DESC, nome""",
            (academia_id,),
        )
        todos = cur.fetchall()
    finally:
        conn.close()

    if filtro == "ativo":
        lista = [d for d in todos if d["ativo"]]
    elif filtro == "inativo":
        lista = [d for d in todos if not d["ativo"]]
    else:
        lista = todos

    em_edicao = next((d for d in todos if d["id"] == editar), None) if editar else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="descontos", lista=lista, filtro=filtro,
        n_ativos=sum(1 for d in todos if d["ativo"]),
        n_inativos=sum(1 for d in todos if not d["ativo"]),
        mostrar_form=bool(novo or em_edicao), em_edicao=em_edicao,
    )
    return render_template("financeiro/painel/descontos.html", **ctx)


@bp_financeiro_painel.route("/descontos/salvar", methods=["POST"])
@login_required
def descontos_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    desconto_id = request.form.get("id", type=int)
    nome = (request.form.get("nome") or "").strip()
    tipo = (request.form.get("tipo") or "percentual").lower()
    if tipo not in ("percentual", "valor_fixo"):
        tipo = "percentual"
    valor = _dec(request.form.get("valor"))
    descricao = (request.form.get("descricao") or "").strip()
    ativo = 1 if (request.form.get("ativo") or "ativo") == "ativo" else 0
    # Checkbox: ausente no POST significa desmarcado, e aí o desconto vale
    # também em atraso. O cálculo já respeitava a coluna; faltava a tela.
    apenas_em_dia = 1 if request.form.get("aplicar_apenas_pagamento_em_dia") == "1" else 0

    if not nome or valor <= 0:
        flash("Informe o nome do desconto e um valor maior que zero.", "danger")
        return _volta("financeiro_painel.descontos", academia_id, novo=1)
    if tipo == "percentual" and valor > 100:
        flash("Um desconto percentual não pode passar de 100%.", "danger")
        return _volta("financeiro_painel.descontos", academia_id, novo=1)

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if desconto_id:
            cur.execute(
                """UPDATE descontos SET nome=%s, tipo=%s, valor=%s, descricao=%s, ativo=%s,
                          aplicar_apenas_pagamento_em_dia=%s
                   WHERE id=%s AND id_academia=%s""",
                (nome, tipo, valor, descricao, ativo, apenas_em_dia, desconto_id, academia_id),
            )
            flash("Desconto atualizado.", "success")
        else:
            cur.execute(
                """INSERT INTO descontos (nome, descricao, tipo, valor, id_academia, ativo,
                                         aplicar_apenas_pagamento_em_dia)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (nome, descricao, tipo, valor, academia_id, ativo, apenas_em_dia),
            )
            flash("Desconto cadastrado.", "success")
        conn.commit()
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — salvar desconto: {e}", exc_info=True)
        flash(f"Não foi possível salvar o desconto: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.descontos", academia_id)


@bp_financeiro_painel.route("/descontos/<int:desconto_id>/alternar", methods=["POST"])
@login_required
def descontos_alternar(desconto_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE descontos SET ativo = IF(COALESCE(ativo,0)=1, 0, 1)
               WHERE id=%s AND id_academia=%s""",
            (desconto_id, academia_id),
        )
        conn.commit()
        flash("Situação do desconto alterada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao alterar o desconto: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.descontos", academia_id)


@bp_financeiro_painel.route("/descontos/<int:desconto_id>/excluir", methods=["POST"])
@login_required
def descontos_excluir(desconto_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT COUNT(*) AS n FROM mensalidade_aluno WHERE id_desconto=%s", (desconto_id,))
        if (cur.fetchone() or {}).get("n"):
            cur.execute("UPDATE descontos SET ativo=0 WHERE id=%s AND id_academia=%s",
                        (desconto_id, academia_id))
            conn.commit()
            flash("O desconto já foi usado em cobranças, então foi desativado em vez de excluído.", "warning")
        else:
            cur.execute("DELETE FROM descontos WHERE id=%s AND id_academia=%s",
                        (desconto_id, academia_id))
            conn.commit()
            flash("Desconto excluído.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao excluir o desconto: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.descontos", academia_id)


# =====================================================================
# Formas de pagamento
# =====================================================================
FORMAS_PADRAO = ["Dinheiro", "PIX", "Cartão de crédito", "Cartão de débito", "Boleto"]


@bp_financeiro_painel.route("/formas")
@login_required
def formas():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    editar = request.args.get("editar", type=int)
    novo = request.args.get("novo") == "1"

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, nome, ordem, COALESCE(ativo,1) AS ativo, criado_em
               FROM formas_pagamento WHERE id_academia=%s ORDER BY ordem, nome""",
            (academia_id,),
        )
        lista = cur.fetchall()

        # Quantas cobranças já usam cada forma — define se dá para excluir.
        cur.execute(
            """SELECT id_forma_pagamento AS fid, COUNT(*) AS n
               FROM mensalidade_aluno WHERE id_forma_pagamento IS NOT NULL
               GROUP BY id_forma_pagamento""",
        )
        usos = {r["fid"]: r["n"] for r in cur.fetchall()}
    finally:
        conn.close()

    for f in lista:
        f["usos"] = usos.get(f["id"], 0)

    em_edicao = next((f for f in lista if f["id"] == editar), None) if editar else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="formas", lista=lista,
        n_ativos=sum(1 for f in lista if f["ativo"]),
        n_inativos=sum(1 for f in lista if not f["ativo"]),
        mostrar_form=bool(novo or em_edicao), em_edicao=em_edicao,
        padroes=FORMAS_PADRAO,
    )
    return render_template("financeiro/painel/formas.html", **ctx)


@bp_financeiro_painel.route("/formas/salvar", methods=["POST"])
@login_required
def formas_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    forma_id = request.form.get("id", type=int)
    nome = (request.form.get("nome") or "").strip()
    ordem = request.form.get("ordem", type=int) or 0
    ativo = 1 if (request.form.get("ativo") or "ativo") == "ativo" else 0

    if not nome:
        flash("Informe o nome da forma de pagamento.", "danger")
        return _volta("financeiro_painel.formas", academia_id, novo=1)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Nome repetido na mesma academia confunde na hora de dar baixa.
        cur.execute(
            """SELECT id FROM formas_pagamento
               WHERE id_academia=%s AND LOWER(nome)=LOWER(%s) AND id <> %s""",
            (academia_id, nome, forma_id or 0),
        )
        if cur.fetchone():
            flash(f'Já existe uma forma chamada "{nome}" nesta academia.', "warning")
            return _volta("financeiro_painel.formas", academia_id)

        if forma_id:
            cur.execute(
                """UPDATE formas_pagamento SET nome=%s, ordem=%s, ativo=%s
                   WHERE id=%s AND id_academia=%s""",
                (nome[:80], ordem, ativo, forma_id, academia_id),
            )
            flash("Forma de pagamento atualizada.", "success")
        else:
            if not ordem:
                cur.execute(
                    "SELECT COALESCE(MAX(ordem),0)+1 AS o FROM formas_pagamento WHERE id_academia=%s",
                    (academia_id,),
                )
                ordem = int((cur.fetchone() or {}).get("o") or 1)
            cur.execute(
                """INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo)
                   VALUES (%s, %s, %s, %s)""",
                (academia_id, nome[:80], ordem, ativo),
            )
            flash("Forma de pagamento cadastrada.", "success")
        conn.commit()
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Painel financeiro — salvar forma: {e}", exc_info=True)
        flash(f"Não foi possível salvar: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)


@bp_financeiro_painel.route("/formas/padrao", methods=["POST"])
@login_required
def formas_padrao():
    """Cria de uma vez as formas mais comuns — atalho para academia recém-criada."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    criadas = 0
    try:
        cur.execute("SELECT LOWER(nome) AS n FROM formas_pagamento WHERE id_academia=%s",
                    (academia_id,))
        existentes = {r["n"] for r in cur.fetchall()}
        cur.execute("SELECT COALESCE(MAX(ordem),0) AS o FROM formas_pagamento WHERE id_academia=%s",
                    (academia_id,))
        ordem = int((cur.fetchone() or {}).get("o") or 0)

        for nome in FORMAS_PADRAO:
            if nome.lower() in existentes:
                continue
            ordem += 1
            cur.execute(
                """INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo)
                   VALUES (%s, %s, %s, 1)""",
                (academia_id, nome, ordem),
            )
            criadas += 1
        conn.commit()
        flash(f"{criadas} forma(s) de pagamento criada(s)." if criadas
              else "As formas padrão já estavam cadastradas.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao criar as formas padrão: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)


@bp_financeiro_painel.route("/formas/<int:forma_id>/alternar", methods=["POST"])
@login_required
def formas_alternar(forma_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE formas_pagamento SET ativo = IF(COALESCE(ativo,1)=1, 0, 1)
               WHERE id=%s AND id_academia=%s""",
            (forma_id, academia_id),
        )
        conn.commit()
        flash("Situação da forma de pagamento alterada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao alterar: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)


@bp_financeiro_painel.route("/formas/<int:forma_id>/excluir", methods=["POST"])
@login_required
def formas_excluir(forma_id):
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Forma já usada em baixas vira inativa: excluir apagaria o histórico.
        cur.execute("SELECT COUNT(*) AS n FROM mensalidade_aluno WHERE id_forma_pagamento=%s",
                    (forma_id,))
        usada = int((cur.fetchone() or {}).get("n") or 0)
        if not usada:
            cur.execute("SELECT COUNT(*) AS n FROM receitas WHERE id_forma_pagamento=%s",
                        (forma_id,))
            usada = int((cur.fetchone() or {}).get("n") or 0)

        if usada:
            cur.execute("UPDATE formas_pagamento SET ativo=0 WHERE id=%s AND id_academia=%s",
                        (forma_id, academia_id))
            conn.commit()
            flash(f"Esta forma já foi usada em {usada} lançamento(s), então foi "
                  "desativada em vez de excluída.", "warning")
        else:
            cur.execute("DELETE FROM formas_pagamento WHERE id=%s AND id_academia=%s",
                        (forma_id, academia_id))
            conn.commit()
            flash("Forma de pagamento excluída.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao excluir: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.formas", academia_id)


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
        meses=_meses_disponiveis(date.today().year, date.today().month + 1
                                 if date.today().month < 12 else 12, 3),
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
    dia_venc = request.form.get("dia_vencimento", type=int) or 10
    dia_venc = min(max(dia_venc, 1), _calendario.monthrange(ano, mes)[1])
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

    vencimento = date(ano, mes, dia_venc)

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

        for aluno_id in alunos_ids:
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
                (aluno_id, ano, mes),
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
        if criadas:
            flash(f"{criadas} cobrança(s) gerada(s) para {fmt_mes(ano, mes)}.", "success")
        else:
            flash("Nenhuma cobrança nova — os alunos selecionados já tinham cobrança no mês.", "warning")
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


def _pode_gerir_financeiro():
    return (current_user.has_role("gestor_academia") or current_user.has_role("admin")
            or current_user.has_role("gestor_associacao"))


@bp_financeiro_painel.route("/contas")
@login_required
def contas():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        lista = fin.saldos_por_conta(cur, academia_id, so_ativas=False)
        total = sum((c["saldo"] for c in lista if c["ativo"]), Decimal("0"))
        cur.execute(
            """SELECT f.id, f.nome, f.id_conta_padrao, c.nome AS conta_nome
               FROM formas_pagamento f
               LEFT JOIN fin_contas c ON c.id = f.id_conta_padrao
               WHERE f.id_academia = %s AND COALESCE(f.ativo,1) = 1
               ORDER BY f.ordem, f.nome""",
            (academia_id,))
        formas = cur.fetchall()
        modo = fin.modo_controle(cur, academia_id)
    finally:
        conn.close()

    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="contas", contas=lista, total=total, formas=formas, modo=modo,
               pode_gerir=_pode_gerir_financeiro())
    return render_template("financeiro/painel/contas.html", **ctx)


@bp_financeiro_painel.route("/contas/nova", methods=["POST"])
@login_required
def contas_nova():
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para criar contas financeiras.", "danger")
        return _volta("financeiro_painel.contas", academia_id)

    nome = (request.form.get("nome") or "").strip()
    tipo = (request.form.get("tipo") or "outra").strip()
    if not nome:
        flash("Informe o nome da conta.", "warning")
        return _volta("financeiro_painel.contas", academia_id)
    try:
        saldo_inicial = Decimal((request.form.get("saldo_inicial") or "0").replace(",", "."))
    except InvalidOperation:
        saldo_inicial = Decimal("0")

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        fin.criar_conta(conn, cur, id_academia=academia_id, nome=nome, tipo=tipo,
                        saldo_inicial=saldo_inicial, data_saldo_inicial=date.today(),
                        usuario_id=current_user.id)
        conn.commit()
        flash(f"Conta {nome} criada.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível criar a conta: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.contas", academia_id)


@bp_financeiro_painel.route("/contas/vincular-forma", methods=["POST"])
@login_required
def contas_vincular_forma():
    """Define em qual conta o dinheiro de cada forma de pagamento cai."""
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para alterar isso.", "danger")
        return _volta("financeiro_painel.contas", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        for chave, valor in request.form.items():
            if not chave.startswith("forma_"):
                continue
            forma_id = int(chave.split("_", 1)[1])
            cur.execute(
                """UPDATE formas_pagamento SET id_conta_padrao = %s
                   WHERE id = %s AND id_academia = %s""",
                (int(valor) if valor else None, forma_id, academia_id))
        conn.commit()
        flash("Contas de destino atualizadas.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível salvar: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.contas", academia_id)


@bp_financeiro_painel.route("/contas/transferir", methods=["POST"])
@login_required
def contas_transferir():
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para transferir entre contas.", "danger")
        return _volta("financeiro_painel.contas", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        valor = Decimal((request.form.get("valor") or "0").replace(".", "").replace(",", "."))
        fin.transferir(conn, cur, id_academia=academia_id,
                       id_conta_origem=request.form.get("origem", type=int),
                       id_conta_destino=request.form.get("destino", type=int),
                       valor=valor, data=date.today(),
                       descricao=(request.form.get("descricao") or "").strip() or None,
                       usuario_id=current_user.id)
        conn.commit()
        flash("Transferência registrada.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível transferir: {e}", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.contas", academia_id)


@bp_financeiro_painel.route("/fluxo")
@login_required
def fluxo():
    """Entradas x saídas do mês: o que entrou (receitas), o que saiu (despesas
    pagas) e o que ainda está previsto — a receber e a pagar."""
    from utils import despesas_pagamento as dp
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    # ?entradas=sem|<id forma>|todas abre a lista das entradas para ajustar a forma.
    filtro = (request.args.get("entradas") or "").strip()
    if filtro not in ("", "sem", "todas") and not filtro.isdigit():
        filtro = ""
    try:
        dados = dp.entradas_saidas(cur, academia_id, ano, mes)
        contas, formas = dp.contas_e_formas(cur, academia_id)
        lista_entradas = (dp.entradas_do_mes(cur, academia_id, dados["inicio"], dados["fim"],
                                             None if filtro == "todas" else filtro)
                          if filtro else None)
    finally:
        conn.close()
    sem_forma = next((f for f in dados["entradas_forma"] if not f["forma_id"]), None)
    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="fluxo", mes=mes, ano=ano, mes_chave=f"{ano:04d}-{mes:02d}",
               mes_label=fmt_mes(ano, mes), contas=contas, formas=formas,
               hoje_iso=date.today().isoformat(), voltar="fluxo",
               filtro_entradas=filtro, lista_entradas=lista_entradas, sem_forma=sem_forma, **dados)
    return render_template("financeiro/painel/fluxo.html", **ctx)


@bp_financeiro_painel.route("/receitas/<int:receita_id>/forma", methods=["POST"])
@login_required
def receita_forma(receita_id):
    """Ajusta a forma de pagamento de uma entrada (e, se ela está no caixa,
    move o lançamento para a conta da forma)."""
    from utils import despesas_pagamento as dp
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dp.trocar_forma_receita(conn, cur, receita_id, academia_id,
                                request.form.get("id_forma_pagamento", type=int),
                                usuario_id=current_user.id)
        conn.commit()
        flash("Forma de pagamento da entrada atualizada.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception:
        conn.rollback()
        current_app.logger.exception("forma da receita %s", receita_id)
        flash("Erro ao atualizar a forma de pagamento.", "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.fluxo", academia_id, mes=request.form.get("mes_chave") or None,
                  entradas=request.form.get("entradas") or None)


@bp_financeiro_painel.route("/permissoes", methods=["GET", "POST"])
@login_required
def permissoes():
    """Quem da equipe vê o financeiro, dá baixa e estorna (MM-16).
    Só o gestor principal (ou admin) altera; ele mesmo tem tudo, sempre."""
    from utils import acesso_academia as acs
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not (current_user.has_role("admin") or acs.eh_principal(academia_id)):
        flash("Só o gestor principal define as permissões do financeiro.", "warning")
        return _volta("financeiro_painel.dashboard", academia_id)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        niveis = acs.tem_niveis_financeiro(cur)
        cols = ", ua.fin_baixar, ua.fin_estornar" if niveis else ", 1 AS fin_baixar, 1 AS fin_estornar"
        cur.execute(
            f"""SELECT u.id, u.nome, ua.gestor_principal, ua.acesso_financeiro {cols},
                       GROUP_CONCAT(DISTINCT r.chave) AS papeis
                FROM usuarios_academias ua
                JOIN usuarios u ON u.id = ua.usuario_id
                JOIN roles_usuario ru ON ru.usuario_id = ua.usuario_id
                     AND ru.academia_id IN (ua.academia_id, 0)
                JOIN roles r ON r.id = ru.role_id AND r.chave IN ('gestor_academia', 'professor')
                WHERE ua.academia_id = %s AND COALESCE(u.ativo, 1) = 1
                GROUP BY u.id, u.nome, ua.gestor_principal, ua.acesso_financeiro, fin_baixar, fin_estornar
                ORDER BY ua.gestor_principal DESC, u.nome""", (academia_id,))
        equipe = cur.fetchall()
        if request.method == "POST":
            mudou = 0
            for p in equipe:
                if p["gestor_principal"]:
                    continue
                ver = request.form.get(f"ver_{p['id']}") == "1"
                baixar = ver and request.form.get(f"baixar_{p['id']}") == "1"
                estornar = ver and request.form.get(f"estornar_{p['id']}") == "1"
                sets, params = ["acesso_financeiro = %s"], [int(ver)]
                if niveis:
                    sets += ["fin_baixar = %s", "fin_estornar = %s"]
                    params += [int(baixar), int(estornar)]
                cur.execute(f"UPDATE usuarios_academias SET {', '.join(sets)} WHERE usuario_id = %s AND academia_id = %s",
                            (*params, p["id"], academia_id))
                antes = (bool(p["acesso_financeiro"]), bool(p["fin_baixar"]), bool(p["fin_estornar"]))
                if antes != (ver, baixar if niveis else antes[1], estornar if niveis else antes[2]):
                    mudou += 1
                    fin.auditar(cur, academia_id, "usuarios_academias", p["id"], "permissoes_financeiro",
                                status_anterior=str(antes), status_novo=str((ver, baixar, estornar)),
                                usuario_id=current_user.id, detalhes=p["nome"])
            conn.commit()
            flash(f"Permissões salvas ({mudou} pessoa{'s' if mudou != 1 else ''} com mudança). "
                  "Valem a partir da próxima tela que cada um abrir.", "success")
            return _volta("financeiro_painel.permissoes", academia_id)
    finally:
        conn.close()
    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="permissoes", equipe=equipe, niveis=niveis)
    return render_template("financeiro/painel/permissoes.html", **ctx)


@bp_financeiro_painel.route("/conferencia")
@login_required
def conferencia():
    """O que não bate entre o gateway, as cobranças e o caixa (utils/conferencia_gateway.py)."""
    from utils import conferencia_gateway as cg
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        dados = cg.pendencias(cur, academia_id)
        conn.commit()   # CREATE TABLE IF NOT EXISTS na primeira vez
    finally:
        conn.close()
    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="conferencia", dias_link_velho=cg.DIAS_LINK_VELHO, **dados)
    return render_template("financeiro/painel/conferencia.html", **ctx)


@bp_financeiro_painel.route("/exportar-contador")
@login_required
def exportar_contador():
    """Excel do movimento do mês para o contador (utils/exportacao_contabil.py).
    Período: ?mes=AAAA-MM (padrão o mês atual) ou ?inicio=&fim= (AAAA-MM-DD)."""
    from flask import Response
    from utils import exportacao_contabil as ex
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _pode_gerir_financeiro():
        flash("Só a gestão da academia exporta o financeiro.", "warning")
        return _volta("financeiro_painel.fluxo", academia_id)
    try:
        inicio = date.fromisoformat(request.args.get("inicio") or "")
        fim = date.fromisoformat(request.args.get("fim") or "")
    except ValueError:
        ano, mes = _mes_ref()
        inicio = date(ano, mes, 1)
        fim = date(ano + (mes == 12), mes % 12 + 1, 1) - timedelta(days=1)
    if fim < inicio:
        inicio, fim = fim, inicio
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
        nome = (cur.fetchone() or {}).get("nome") or ""
        conteudo, _ = ex.planilha(cur, academia_id, nome, inicio, fim)
    finally:
        conn.close()
    arq = f"financeiro-{inicio:%Y-%m-%d}-a-{fim:%Y-%m-%d}.xlsx"
    return Response(conteudo,
                    mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{arq}"'})


@bp_financeiro_painel.route("/extrato")
@login_required
def extrato():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    id_conta = request.args.get("conta", type=int)
    ano, mes = _mes_ref()
    inicio = date(ano, mes, 1)
    fim = date(ano + (mes == 12), (mes % 12) + 1, 1) - timedelta(days=1)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        lista_contas = fin.saldos_por_conta(cur, academia_id)
        # Quantos lançamentos cada conta teve NO MÊS. Sem isso, quem abre numa
        # conta parada vê "nenhuma movimentação" e conclui que o extrato está
        # quebrado — quando o dinheiro está na conta ao lado.
        try:
            cur.execute(
                """SELECT id_conta, COUNT(*) AS n FROM fin_lancamentos
                   WHERE id_academia = %s AND status = 'efetivado'
                     AND COALESCE(data_efetivacao, data_competencia) BETWEEN %s AND %s
                   GROUP BY id_conta""",
                (academia_id, inicio, fim),
            )
            _mov = {r["id_conta"]: r["n"] for r in cur.fetchall() or []}
        except Exception:
            _mov = {}
        for _c in lista_contas:
            _c["movimentos_mes"] = _mov.get(_c["id"], 0)
        # Abre numa conta que teve movimento no mês; só cai na primeira se
        # nenhuma teve.
        if not id_conta and lista_contas:
            _com_mov = [c for c in lista_contas if c["movimentos_mes"]]
            id_conta = (_com_mov or lista_contas)[0]["id"]
        dados = (fin.extrato(cur, academia_id, id_conta=id_conta, inicio=inicio, fim=fim)
                 if id_conta else
                 {"linhas": [], "saldo_inicial": Decimal("0"), "entradas": Decimal("0"),
                  "saidas": Decimal("0"), "saldo_final": Decimal("0")})
    finally:
        conn.close()

    # Fechamento do mês em foco (fin_fechamentos).
    conn = get_db_connection()
    try:
        _c = conn.cursor(dictionary=True)
        _c.execute("""SELECT f.*, u.nome AS fechado_por_nome FROM fin_fechamentos f
                      LEFT JOIN usuarios u ON u.id = f.fechado_por
                      WHERE f.id_academia = %s AND f.ano = %s AND f.mes = %s""", (academia_id, ano, mes))
        fechamento = _c.fetchone()
    finally:
        conn.close()
    pode_fechar = fim < date.today() and not (fechamento and fechamento["status"] == "fechado")

    ctx = _ctx_base(academia_id)
    ctx.update(fechamento=fechamento, pode_fechar=pode_fechar)
    ctx.update(fin_aba="extrato", contas=lista_contas, id_conta=id_conta,
               mes=mes, ano=ano, mes_chave=f"{ano:04d}-{mes:02d}",
               mes_label=fmt_mes(ano, mes), pode_gerir=_pode_gerir_financeiro(), **dados)
    return render_template("financeiro/painel/extrato.html", **ctx)


@bp_financeiro_painel.route("/fechamento", methods=["POST"])
@login_required
def fechamento():
    """Fecha ou reabre o mês (utils/financeiro_core.fechar_mes / reabrir_mes)."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref_form()
    if not _pode_gerir_financeiro():
        flash("Só a gestão da academia fecha ou reabre o mês.", "warning")
        return _volta("financeiro_painel.extrato", academia_id, mes=f"{ano:04d}-{mes:02d}")
    acao = request.form.get("acao")
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if acao == "fechar":
            total = fin.fechar_mes(conn, cur, academia_id, ano, mes, usuario_id=current_user.id)
            flash(f"{mes:02d}/{ano} fechado. Saldo das contas no fim do mês: {fmt_moeda(total)}. "
                  "Nada mais entra, sai ou é estornado com data nesse mês.", "success")
        elif acao == "reabrir":
            fin.reabrir_mes(conn, cur, academia_id, ano, mes, request.form.get("motivo"),
                            usuario_id=current_user.id)
            flash(f"{mes:02d}/{ano} reaberto. O motivo ficou registrado.", "success")
        conn.commit()
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    finally:
        conn.close()
    return _volta("financeiro_painel.extrato", academia_id, mes=f"{ano:04d}-{mes:02d}")


def _mes_ref_form():
    bruto = (request.form.get("mes") or "").strip()
    try:
        return int(bruto[:4]), int(bruto[5:7])
    except ValueError:
        return _mes_ref()


@bp_financeiro_painel.route("/controle", methods=["GET", "POST"])
@login_required
def controle():
    """Configuração do nível do controle financeiro, com o diagnóstico do legado."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    if request.method == "POST":
        if not _pode_gerir_financeiro():
            flash("Você não tem permissão para alterar o controle financeiro.", "danger")
            return _volta("financeiro_painel.controle", academia_id)

        acao = request.form.get("acao")
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            if acao == "preparar_contas":
                r = fin.preparar_contas(conn, cur, academia_id, usuario_id=current_user.id)
                conn.commit()
                flash(f"{len(r['criadas'])} conta(s) criada(s) e "
                      f"{len(r['vinculadas'])} forma(s) de pagamento vinculada(s).", "success")
            elif acao == "importar_legado":
                conn.close()
                r = migrar_academia(academia_id, usuario_id=current_user.id, simular=False)
                flash(f"{r['receitas']} receita(s) e {r['despesas']} despesa(s) "
                      "espelhadas no razão.", "success")
                return _volta("financeiro_painel.controle", academia_id)
            elif acao == "modo":
                novo = request.form.get("modo")
                if novo == fin.MODO_TOTAL:
                    conn.close()
                    diag = diagnosticar(academia_id)
                    if not diag["pode_ativar_total"]:
                        flash("Resolva as pendências abaixo antes de ativar o Controle Total.",
                              "warning")
                        return _volta("financeiro_painel.controle", academia_id)
                    conn = get_db_connection()
                    cur = conn.cursor(dictionary=True)
                fin.definir_modo(conn, cur, academia_id, novo, usuario_id=current_user.id)
                conn.commit()
                flash(f"Controle financeiro agora está em modo {novo}.", "success")
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            flash(f"Não foi possível concluir: {e}", "danger")
        finally:
            try:
                conn.close()
            except Exception:
                pass
        return _volta("financeiro_painel.controle", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        modo = fin.modo_controle(cur, academia_id)
        total = fin.saldo_total(cur, academia_id)
    finally:
        conn.close()

    diag = diagnosticar(academia_id)
    previa = migrar_academia(academia_id, simular=True) if diag["contas_cadastradas"] else None

    ctx = _ctx_base(academia_id)
    ctx.update(fin_aba="controle", modo=modo, diagnostico=diag, previa=previa,
               saldo_total=total, pode_gerir=_pode_gerir_financeiro())
    return render_template("financeiro/painel/controle.html", **ctx)


@bp_financeiro_painel.route("/extrato/<int:lanc_id>/conta", methods=["POST"])
@login_required
def extrato_reatribuir(lanc_id):
    """Corrige a conta de um lançamento — o vínculo que o histórico não tinha."""
    academia_id = _get_academia_id()
    if not academia_id or not _pode_gerir_financeiro():
        flash("Você não tem permissão para alterar lançamentos.", "danger")
        return _volta("financeiro_painel.extrato", academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # O lançamento tem de ser da academia em contexto.
        cur.execute("SELECT id_academia FROM fin_lancamentos WHERE id = %s", (lanc_id,))
        dono = cur.fetchone()
        if not dono or int(dono["id_academia"]) != int(academia_id):
            flash("Lançamento não encontrado nesta academia.", "danger")
            return _volta("financeiro_painel.extrato", academia_id)

        fin.reatribuir_conta(conn, cur, lanc_id, request.form.get("conta", type=int),
                             motivo=(request.form.get("motivo") or "").strip() or None,
                             usuario_id=current_user.id)
        conn.commit()
        flash("Conta do lançamento corrigida.", "success")
    except fin.ErroFinanceiro as e:
        conn.rollback()
        flash(str(e), "danger")
    except Exception as e:
        conn.rollback()
        flash(f"Não foi possível corrigir: {e}", "danger")
    finally:
        conn.close()
    return redirect(request.referrer
                    or url_for("financeiro_painel.extrato", academia_id=academia_id))


# =====================================================================
# Cobrança familiar — uma cobrança única para as mensalidades de irmãos
# =====================================================================
def _familias_view(academia_id, ano, mes):
    """Famílias candidatas da academia, cada uma com a cobrança do mês em foco.

    "Candidata" é todo responsável financeiro com 2+ alunos ativos; a academia
    escolhe quais realmente cobram junto. A cobrança do mês só existe para as
    ativadas — e pode não existir mesmo assim, quando os irmãos já pagaram ou
    ainda não há mensalidade gerada no mês.
    """
    from utils import cobranca_familia as cf

    familias = cf.familias_candidatas(academia_id)
    if not familias:
        return []
    ids = [f["familia_id"] for f in familias if f.get("familia_id")]
    grupos = {}
    if ids:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            _ph = ",".join(["%s"] * len(ids))
            cur.execute(
                f"""SELECT g.* FROM cobranca_grupo g
                    WHERE g.familia_id IN ({_ph}) AND g.competencia = %s""",
                (*ids, date(ano, mes, 1)),
            )
            for g in cur.fetchall() or []:
                grupos[g["familia_id"]] = g
            if grupos:
                gids = list({g["id"] for g in grupos.values()})
                _ph2 = ",".join(["%s"] * len(gids))
                cur.execute(
                    f"""SELECT i.grupo_id, i.valor, a.nome AS aluno_nome, ma.status AS ma_status
                        FROM cobranca_grupo_item i
                        JOIN alunos a ON a.id = i.aluno_id
                        JOIN mensalidade_aluno ma ON ma.id = i.mensalidade_aluno_id
                        WHERE i.grupo_id IN ({_ph2}) ORDER BY a.nome""",
                    tuple(gids),
                )
                por_grupo = {}
                for it in cur.fetchall() or []:
                    por_grupo.setdefault(it["grupo_id"], []).append(it)
                for g in grupos.values():
                    g["itens"] = por_grupo.get(g["id"], [])
        finally:
            cur.close()
            conn.close()
    for f in familias:
        f["grupo"] = grupos.get(f.get("familia_id"))
    return familias


@bp_financeiro_painel.route("/familias")
@login_required
def familias():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()
    lista = _familias_view(academia_id, ano, mes)
    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="familias", fin_aba="familias",
        lista=lista, ano=ano, mes=mes,
        mes_label=fmt_mes(ano, mes),
        mes_chave=f"{ano:04d}-{mes:02d}",
        meses=_meses_disponiveis(date.today().year, date.today().month, 6),
        n_ativas=sum(1 for f in lista if f.get("ativo")),
        gateway_ok=_gateway_ativo(_gateway_config_academia(academia_id)),
        formas=_formas_ativas(academia_id), hoje=date.today(), hoje_iso=date.today().isoformat(),
    )
    return render_template("financeiro/painel/familias.html", **ctx)


def _formas_ativas(academia_id):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""SELECT id, nome FROM formas_pagamento
                       WHERE id_academia = %s AND COALESCE(ativo, 1) = 1 ORDER BY ordem, nome""",
                    (academia_id,))
        return cur.fetchall()
    finally:
        conn.close()


@bp_financeiro_painel.route("/familias/ativar", methods=["POST"])
@login_required
def familias_ativar():
    """Passa a cobrar aquela família junto e já monta a cobrança do mês em foco."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    from utils import cobranca_familia as cf

    cpf = (request.form.get("cpf") or "").strip()
    ano, mes = _mes_ref()
    fid = cf.ativar_familia(academia_id, cpf)
    if not fid:
        flash("Não foi possível ativar: a família precisa de pelo menos dois alunos ativos.", "warning")
        return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    r = cf.montar_grupo(fid, ano, mes)
    if r.get("grupo_id"):
        flash(f"Cobrança familiar ativada. {len(r['itens'])} mensalidades de "
              f"{fmt_mes(ano, mes)} somam R$ {r['valor_total']:.2f}".replace(".", ",") + ".", "success")
    else:
        flash("Cobrança familiar ativada. Ainda não há mensalidades em aberto suficientes "
              "neste mês — o grupo é montado sozinho na próxima geração.", "info")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


def _da_academia(tabela, registro_id, academia_id):
    """O registro (familia_cobranca / cobranca_grupo) é da academia da sessão?
    As rotas de família recebiam o id da URL sem conferir o dono: o gestor de
    uma academia desativava, remontava, cobrava e baixava a família de outra."""
    assert tabela in ("familia_cobranca", "cobranca_grupo")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT 1 FROM {tabela} WHERE id = %s AND id_academia = %s",
                    (registro_id, academia_id))
        return cur.fetchone() is not None
    finally:
        conn.close()


@bp_financeiro_painel.route("/familias/<int:familia_id>/desativar", methods=["POST"])
@login_required
def familias_desativar(familia_id):
    """Volta a família para cobrança individual, soltando o grupo ainda em aberto."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("familia_cobranca", familia_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    cf.desativar_familia(familia_id)
    flash("Família voltou para cobrança individual. As mensalidades em aberto "
          "voltam a ser cobradas uma a uma.", "success")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


@bp_financeiro_painel.route("/familias/<int:familia_id>/montar", methods=["POST"])
@login_required
def familias_montar(familia_id):
    """Remonta a cobrança do mês — depois de mudar valor, desconto ou vencimento."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("familia_cobranca", familia_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    try:
        r = cf.montar_grupo(familia_id, ano, mes)
    except Exception as e:
        current_app.logger.error(f"Remontar grupo {familia_id}: {e}", exc_info=True)
        flash(f"Erro ao montar a cobrança: {e}", "danger")
        return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    motivo = r.get("motivo")
    if r.get("grupo_id") and not motivo:
        flash(f"Cobrança de {fmt_mes(ano, mes)} montada: {len(r['itens'])} mensalidades, "
              f"R$ {r['valor_total']:.2f}".replace(".", ",") + ".", "success")
    elif motivo == "grupo_pago":
        flash("A cobrança deste mês já foi paga.", "info")
    elif motivo == "itens_insuficientes":
        flash("Sobrou menos de duas mensalidades em aberto neste mês — as que restaram "
              "voltam para a cobrança individual.", "info")
    else:
        flash("Nada a montar neste mês.", "info")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


@bp_financeiro_painel.route("/familias/grupo/<int:grupo_id>/link", methods=["POST"])
@login_required
def familias_gerar_link(grupo_id):
    """Emite (ou reemite) a cobrança única no gateway."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("cobranca_grupo", grupo_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    ok, msg = cf.gerar_link(grupo_id, forcar=request.form.get("forcar") == "1")
    flash(msg, "success" if ok else "danger")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


@bp_financeiro_painel.route("/familias/grupo/<int:grupo_id>/baixar", methods=["POST"])
@login_required
def familias_baixar(grupo_id):
    """Baixa manual: a família pagou por fora (PIX direto na chave, dinheiro)."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("cobranca_grupo", grupo_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    valor = request.form.get("valor")
    valor = float(_dec(valor)) if valor else None
    try:
        data_pag = date.fromisoformat((request.form.get("data_pagamento") or "")[:10])
    except ValueError:
        data_pag = None
    if data_pag and data_pag > date.today():
        flash("A data do pagamento não pode ser no futuro.", "danger")
        return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    _c = get_db_connection()
    try:
        if fin.mes_fechado(_c.cursor(), academia_id, data_pag or date.today()):
            flash("Esse mês está fechado. Reabra o período para lançar nele.", "danger")
            return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    finally:
        _c.close()
    forma = request.form.get("id_forma_pagamento", type=int)
    if forma:
        conn = get_db_connection(); cur = conn.cursor()
        try:
            cur.execute("SELECT 1 FROM formas_pagamento WHERE id = %s AND id_academia = %s", (forma, academia_id))
            if not cur.fetchone():
                forma = None
        finally:
            conn.close()
    if cf.baixar_grupo(grupo_id, valor, "manual", data_pagamento=data_pag, id_forma_pagamento=forma):
        flash("Cobrança familiar baixada. Todas as mensalidades do grupo foram "
              "marcadas como pagas e as receitas lançadas por aluno.", "success")
    else:
        flash("Não foi possível baixar esta cobrança.", "danger")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


# =====================================================================
# Régua de cobrança  (tabelas `cobranca_regua_etapa` / `cobranca_regua_config`)
# =====================================================================
# A cobrança automática mandava mensagem todo dia enquanto a mensalidade
# estivesse vencida. Aqui o gestor diz EM QUE DIAS o sistema fala — e o job
# diário passa a consultar essa régua antes de enviar qualquer coisa.
@bp_financeiro_painel.route("/regua")
@login_required
def regua():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    from utils import regua_cobranca as rc

    cfg = rc.carregar(academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    automacao = 0
    suspensos, alunos_lista = [], []
    try:
        cur.execute(
            "SELECT COALESCE(whatsapp_lembrete_mensalidade, 0) AS on_off "
            "FROM academias WHERE id = %s",
            (academia_id,),
        )
        automacao = int((cur.fetchone() or {}).get("on_off") or 0)
    except Exception:
        pass
    try:
        cur.execute(
            """SELECT id, nome, cobranca_suspensa, cobranca_suspensa_ate,
                      cobranca_suspensa_motivo
               FROM alunos
               WHERE id_academia = %s AND COALESCE(ativo, 1) = 1
               ORDER BY nome""",
            (academia_id,),
        )
        alunos_lista = cur.fetchall()
        suspensos = [a for a in alunos_lista if rc.suspenso(a)]
    except Exception:
        # Migração ainda não rodou: a tela abre igual, só sem o bloco de pausa.
        alunos_lista, suspensos = [], []
    finally:
        cur.close(); conn.close()

    # Simulador: com um vencimento, mostra as datas em que a régua falaria.
    venc_txt = (request.args.get("venc") or "").strip()
    try:
        venc_sim = date.fromisoformat(venc_txt) if venc_txt else date.today().replace(day=10)
    except ValueError:
        venc_sim = date.today().replace(day=10)
    simulacao = rc.simular(cfg["individual"], venc_sim)

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="regua", fin_aba="regua",
        cfg=cfg, automacao=automacao,
        rotulo=rc.rotulo, rotulo_consolidada=rc.rotulo_consolidada,
        simulacao=simulacao, venc_sim=venc_sim,
        alunos_lista=alunos_lista, suspensos=suspensos,
        tem_suspensao=bool(alunos_lista),
    )
    return render_template("financeiro/painel/regua.html", **ctx)


def _etapas_do_form(prefixo):
    """Lê as linhas repetidas do formulário da régua (dias/ativo/mensagem).

    O ativo vai num hidden espelhado pelo checkbox: checkbox desmarcado não é
    enviado, e a lista sairia desalinhada das outras.
    """
    dias = request.form.getlist(prefixo + "_dias")
    ativos = request.form.getlist(prefixo + "_ativo")
    msgs = request.form.getlist(prefixo + "_msg")
    etapas = []
    for i, d in enumerate(dias):
        if str(d).strip() == "":
            continue
        etapas.append({
            "dias": d,
            "ativo": (ativos[i] if i < len(ativos) else "1") == "1",
            "mensagem": msgs[i] if i < len(msgs) else None,
        })
    return etapas


@bp_financeiro_painel.route("/regua/salvar", methods=["POST"])
@login_required
def regua_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    from utils import regua_cobranca as rc

    # O liga/desliga é o mesmo interruptor da tela do WhatsApp — não existe um
    # segundo estado de "cobrança automática" para desencontrar do primeiro.
    automacao = 1 if request.form.get("automacao") == "1" else 0
    try:
        conn = get_db_connection(); cur = conn.cursor()
        cur.execute("UPDATE academias SET whatsapp_lembrete_mensalidade = %s WHERE id = %s",
                    (automacao, academia_id))
        conn.commit(); cur.close(); conn.close()
    except Exception:
        pass

    hora = request.form.get("hora_envio", type=int)
    hora = hora if hora is not None and 0 <= hora <= 23 else 9
    consolidar = request.form.get("consolidar_apos", type=int) or 2
    tratativa = request.form.get("tratativa_apos", type=int) or 0
    consolidar = max(2, min(12, consolidar))
    # 0 desliga a tratativa: a régua consolidada segue cobrando sem teto.
    tratativa = max(0, min(24, tratativa))
    if tratativa and tratativa <= consolidar:
        tratativa = consolidar + 1

    ok_cfg = rc.salvar_config(academia_id, hora, consolidar, tratativa)
    ok_ind = rc.salvar_etapas(academia_id, "individual", _etapas_do_form("ind"))
    ok_con = rc.salvar_etapas(academia_id, "consolidada", _etapas_do_form("cons"))

    if ok_cfg and ok_ind and ok_con:
        flash("Régua de cobrança salva.", "success")
    else:
        flash("Não foi possível salvar a régua. Rode a migração "
              "`migrations/executar_regua_cobranca.py` e tente de novo.", "danger")
    return _volta("financeiro_painel.regua", academia_id)


@bp_financeiro_painel.route("/regua/suspensao", methods=["POST"])
@login_required
def regua_suspensao():
    """Pausa (ou retoma) a cobrança automática de um aluno.

    O job continua processando o aluno; ele só não recebe mensagem. Serve para
    acordo em andamento, bolsa temporária, luto — situações em que a cobrança
    automática faz estrago.
    """
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    aluno_id = request.form.get("aluno_id", type=int)
    acao = (request.form.get("acao") or "suspender").strip()
    motivo = (request.form.get("motivo") or "").strip()[:255] or None
    ate_txt = (request.form.get("ate") or "").strip()
    indeterminado = request.form.get("indeterminado") == "1"

    if not aluno_id:
        flash("Selecione um aluno.", "danger")
        return _volta("financeiro_painel.regua", academia_id)

    ate = None
    if not indeterminado and ate_txt:
        try:
            ate = date.fromisoformat(ate_txt[:10])
        except ValueError:
            flash("Data inválida para a suspensão.", "danger")
            return _volta("financeiro_painel.regua", academia_id)
    if acao == "suspender" and not indeterminado and not ate:
        flash("Informe até quando suspender, ou marque tempo indeterminado.", "warning")
        return _volta("financeiro_painel.regua", academia_id)

    conn = get_db_connection(); cur = conn.cursor()
    try:
        if acao == "retomar":
            cur.execute(
                """UPDATE alunos SET cobranca_suspensa = 0, cobranca_suspensa_ate = NULL,
                          cobranca_suspensa_motivo = NULL
                   WHERE id = %s AND id_academia = %s""",
                (aluno_id, academia_id),
            )
            flash("Cobrança automática retomada.", "success")
        else:
            cur.execute(
                """UPDATE alunos SET cobranca_suspensa = %s, cobranca_suspensa_ate = %s,
                          cobranca_suspensa_motivo = %s
                   WHERE id = %s AND id_academia = %s""",
                (1 if indeterminado else 0, ate, motivo, aluno_id, academia_id),
            )
            flash("Cobrança suspensa para este aluno.", "success")
        conn.commit()
    except Exception:
        conn.rollback()
        flash("Não foi possível salvar a suspensão. A migração da régua já rodou?", "danger")
    finally:
        cur.close(); conn.close()
    return _volta("financeiro_painel.regua", academia_id)


# =====================================================================
# Contratos
# =====================================================================
@bp_financeiro_painel.route("/contratos")
@login_required
def contratos():
    """Os contratos da academia: quem paga o quê, por qual pacote e por quem.

    Até aqui os contratos só nasciam da migração e da geração automática. Esta
    tela é onde o gestor cria o contrato de um aluno novo, junta irmãos num
    contrato de família ou encerra o de quem saiu.
    """
    from utils import contratos as ct
    from utils.multimodalidade import contexto_id

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    status = (request.args.get("status") or "ativo").strip().lower()
    if status not in ct.STATUS_VALIDOS + ("todos",):
        status = "ativo"
    busca = (request.args.get("busca") or "").strip()

    lista = ct.listar(academia_id, status=status,
                      modalidade_id=contexto_id(academia_id), busca=busca or None)

    # Edição abre o mesmo formulário do "novo", já preenchido — o padrão das
    # outras telas do painel (?novo=1 / ?editar=<id>).
    em_edicao = None
    editar_id = request.args.get("editar", type=int)
    if editar_id:
        em_edicao = next((c for c in ct.listar(academia_id, status="todos")
                          if c["id"] == editar_id), None)
        if not em_edicao:
            flash("Contrato não encontrado nesta academia.", "warning")

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="contratos", fin_aba="contratos",
        lista=lista, status=status, busca=busca, em_edicao=em_edicao,
        alunos=ct.alunos_para_contrato(academia_id),
        planos=ct.planos_da_academia(academia_id),
        total_ativos=sum(1 for c in lista if c.get("status") == "ativo"),
    )
    return render_template("financeiro/painel/contratos.html", **ctx)


def _alunos_do_formulario():
    """Lê as linhas de aluno do formulário.

    Os campos chegam como listas paralelas (`aluno_id[]` e `valor[]`) porque a
    tela monta as linhas no navegador. Linha sem aluno é descartada aqui, não no
    JavaScript: o formulário pode ser enviado sem ele.
    """
    ids = request.form.getlist("aluno_id[]")
    valores = request.form.getlist("valor[]")
    alunos = []
    for pos, bruto in enumerate(ids):
        try:
            aluno_id = int(bruto)
        except (TypeError, ValueError):
            continue
        alunos.append({"aluno_id": aluno_id,
                       "valor": valores[pos] if pos < len(valores) else "0"})
    return alunos


@bp_financeiro_painel.route("/contratos/salvar", methods=["POST"])
@login_required
def contratos_salvar():
    from utils import contratos as ct

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    dados = {
        "id": request.form.get("id", type=int) or None,
        "mensalidade_id": request.form.get("mensalidade_id", type=int) or None,
        "familia": request.form.get("familia") == "1",
        "responsavel_cpf": request.form.get("responsavel_cpf"),
        "responsavel_nome": request.form.get("responsavel_nome"),
        "dia_vencimento": request.form.get("dia_vencimento"),
        "data_inicio": request.form.get("data_inicio"),
        "data_fim": request.form.get("data_fim"),
        "status": request.form.get("status"),
        "observacoes": request.form.get("observacoes"),
        "alunos": _alunos_do_formulario(),
    }
    contrato_id, erro = ct.salvar(
        academia_id, dados,
        usuario_id=getattr(current_user, "id", None),
        ip=request.headers.get("X-Forwarded-For") or request.remote_addr)
    if erro:
        flash(erro, "danger")
    else:
        flash("Contrato salvo." if dados["id"] else "Contrato criado.", "success")
    return _volta("financeiro_painel.contratos", academia_id)


@bp_financeiro_painel.route("/contratos/<int:contrato_id>/status", methods=["POST"])
@login_required
def contratos_status(contrato_id):
    from utils import contratos as ct

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    novo = (request.form.get("status") or "").strip().lower()
    ok, erro = ct.alterar_status(
        contrato_id, academia_id, novo,
        usuario_id=getattr(current_user, "id", None),
        ip=request.headers.get("X-Forwarded-For") or request.remote_addr,
        motivo=request.form.get("motivo"))
    if erro:
        flash(erro, "danger")
    elif ok:
        rotulos = {"ativo": "reativado", "suspenso": "suspenso",
                   "encerrado": "encerrado", "cancelado": "cancelado"}
        flash(f"Contrato {rotulos.get(novo, 'atualizado')}. "
              "As cobranças já emitidas não foram alteradas.", "success")
    return _volta("financeiro_painel.contratos", academia_id,
                  status=request.form.get("voltar_status") or "ativo")


# =====================================================================
# Monitor da cobrança automática
# =====================================================================
@bp_financeiro_painel.route("/monitor")
@login_required
def monitor():
    """O que a régua está cobrando de quem, e o que já falou.

    A cobrança automática funcionava às cegas: quando um responsável reclamava
    de estar sendo cobrado, não havia tela para conferir. Aqui cada
    destinatário aparece com o que deve, o que já recebeu e quando será o
    próximo aviso — tudo lido das mesmas funções que decidem o envio.
    """
    from utils import monitor_cobranca as mon

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    situacao = (request.args.get("situacao") or "").strip()
    busca = (request.args.get("busca") or "").strip().lower()

    dados = mon.panorama(academia_id)
    lista = dados["destinatarios"]
    if situacao:
        lista = [d for d in lista if d["situacao"] == situacao]
    if busca:
        def bate(d):
            if busca in (d["responsavel"] or "").lower():
                return True
            return any(busca in (a["nome"] or "").lower() for a in d["alunos"])
        lista = [d for d in lista if bate(d)]

    automacao = 0
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT COALESCE(whatsapp_lembrete_mensalidade, 0) AS on_off "
                    "FROM academias WHERE id = %s", (academia_id,))
        automacao = int((cur.fetchone() or {}).get("on_off") or 0)
        cur.close(); conn.close()
    except Exception:
        pass

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="monitor", fin_aba="monitor",
        lista=lista, resumo=mon.resumo(dados), cfg=dados["cfg"],
        hoje=dados["hoje"], situacao=situacao, busca=busca,
        automacao=automacao,
    )
    return render_template("financeiro/painel/monitor.html", **ctx)
