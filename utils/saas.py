"""Assinatura do sistema: a academia paga mensalmente pelo uso da plataforma.

- Cada academia com assinatura ligada tem uma fatura por mês. As faturas nascem
  sozinhas, sem cron: toda leitura passa por `garantir_faturas`, que é
  idempotente (UNIQUE academia+competência).
- Configuração em dois níveis: `saas_config` traz o padrão (conta recebedora,
  dia 10, aviso 5 dias antes) e cada `saas_assinatura` pode sobrescrever dia,
  aviso, conta recebedora e meio de pagamento (NULL = padrão).
- A conta recebedora é uma academia do sistema (padrão: PEVS, id 14): a cobrança
  é emitida com as credenciais dela, no meio escolhido (InfinitePay, Cora, Asaas,
  Mercado Pago, EFÍ, SumUp — os que ela tiver configurado). A referência é
  `saas-<id da fatura>`; a baixa entra pelos mesmos webhooks das mensalidades
  (blueprints/financeiro/routes.py), que chamam `baixar`.
- O dinheiro é do dono do sistema: a baixa NÃO lança receita na academia recebedora.

As funções recebem um cursor dictionary=True e não fazem commit.
"""
from datetime import date, datetime

from dateutil.relativedelta import relativedelta

GATEWAYS = {"infinitepay": "InfinitePay (link: PIX ou cartão)", "cora": "Cora (PIX)",
            "asaas": "Asaas (PIX)", "mercadopago": "Mercado Pago (PIX)", "efi": "EFÍ (PIX)",
            "sumup": "SumUp (link: cartão)"}


def config(cur):
    """Configuração padrão (vale quando a academia não define a sua)."""
    cur.execute("SELECT academia_recebedora_id, dia_vencimento, dias_aviso FROM saas_config WHERE id = 1")
    return cur.fetchone() or {"academia_recebedora_id": None, "dia_vencimento": 10, "dias_aviso": 5}


def config_academia(cur, academia_id, padrao=None):
    """Configuração efetiva da academia: a dela onde houver, o padrão no resto."""
    padrao = padrao or config(cur)
    cur.execute("""SELECT dia_vencimento, dias_aviso, academia_recebedora_id, gateway
                   FROM saas_assinatura WHERE academia_id = %s""", (academia_id,))
    a = cur.fetchone() or {}
    return {
        "dia_vencimento": a.get("dia_vencimento") or padrao.get("dia_vencimento") or 10,
        "dias_aviso": a.get("dias_aviso") if a.get("dias_aviso") is not None else (padrao.get("dias_aviso") or 5),
        "academia_recebedora_id": a.get("academia_recebedora_id") or padrao.get("academia_recebedora_id"),
        "gateway": a.get("gateway") or None,
    }


def _vencimento(competencia, dia):
    ultimo = (competencia + relativedelta(months=1) - relativedelta(days=1)).day
    return competencia.replace(day=min(int(dia or 10), ultimo))


def garantir_faturas(cur, academia_id=None, hoje=None):
    """Cria a fatura do mês corrente e, passado o vencimento dele, a do mês
    seguinte — assim sempre existe um "próximo vencimento". Não cria nada
    anterior ao início da assinatura nem retroativo a meses passados."""
    hoje = hoje or date.today()
    padrao = config(cur)
    filtro, params = "", []
    if academia_id:
        filtro, params = " AND academia_id = %s", [academia_id]
    cur.execute(f"""SELECT academia_id, valor, inicio, dia_vencimento FROM saas_assinatura
                    WHERE ativo = 1 AND valor > 0{filtro}""", tuple(params))
    criadas = 0
    este_mes = hoje.replace(day=1)
    for a in cur.fetchall() or []:
        dia = a.get("dia_vencimento") or padrao.get("dia_vencimento") or 10
        inicio = a.get("inicio") or hoje
        meses = [este_mes]
        if hoje > _vencimento(este_mes, dia):
            meses.append(este_mes + relativedelta(months=1))
        for comp in meses:
            venc = _vencimento(comp, dia)
            if venc < inicio:
                continue
            cur.execute(
                """INSERT IGNORE INTO saas_fatura (academia_id, competencia, vencimento, valor)
                   VALUES (%s, %s, %s, %s)""",
                (a["academia_id"], comp, venc, a["valor"]))
            criadas += cur.rowcount or 0
    return criadas


def realinhar_vencimentos(cur, academia_id, hoje=None):
    """Depois de mudar o dia de vencimento: ajusta as faturas em aberto que ainda
    não venceram. Cobrança já emitida para elas é descartada (gera de novo)."""
    hoje = hoje or date.today()
    dia = config_academia(cur, academia_id)["dia_vencimento"]
    cur.execute("""SELECT id, competencia, vencimento FROM saas_fatura
                   WHERE academia_id = %s AND status = 'pendente' AND vencimento >= %s""",
                (academia_id, hoje))
    n = 0
    for f in cur.fetchall() or []:
        novo = _vencimento(f["competencia"], dia)
        if novo != f["vencimento"]:
            cur.execute("""UPDATE saas_fatura SET vencimento = %s, link = NULL, link_valor = NULL,
                                  payment_id = NULL, pix_copia_cola = NULL, gateway = NULL,
                                  recebedora_id = NULL WHERE id = %s""", (novo, f["id"]))
            n += 1
    return n


def _decorar(f, hoje):
    if not f:
        return f
    f = dict(f)
    f["atrasada"] = f["status"] == "pendente" and f["vencimento"] < hoje
    f["dias"] = (f["vencimento"] - hoje).days
    f["situacao"] = ("Paga" if f["status"] == "pago" else "Cancelada" if f["status"] == "cancelado"
                     else "Atrasada" if f["atrasada"] else "Em aberto")
    return f


def resumo(cur, academia_id, hoje=None):
    """{assinatura, config, proxima, em_aberto, historico} da academia."""
    hoje = hoje or date.today()
    garantir_faturas(cur, academia_id, hoje)
    cur.execute("SELECT * FROM saas_assinatura WHERE academia_id = %s", (academia_id,))
    assinatura = cur.fetchone()
    cur.execute("SELECT * FROM saas_fatura WHERE academia_id = %s ORDER BY competencia DESC", (academia_id,))
    historico = [_decorar(f, hoje) for f in cur.fetchall() or []]
    em_aberto = sorted([f for f in historico if f["status"] == "pendente"], key=lambda f: f["vencimento"])
    return {
        "assinatura": assinatura,
        "config": config_academia(cur, academia_id),
        "proxima": em_aberto[0] if em_aberto else None,
        "em_aberto": em_aberto,
        "historico": historico,
    }


def aviso(cur, academia_id, hoje=None):
    """Fatura que deve aparecer no aviso do topo, ou None.

    Aparece a partir de `dias_aviso` dias antes do vencimento e fica até ser
    paga. Se houver mais de uma em aberto, mostra a mais antiga."""
    if not academia_id:
        return None
    hoje = hoje or date.today()
    garantir_faturas(cur, academia_id, hoje)
    limite = hoje + relativedelta(days=int(config_academia(cur, academia_id)["dias_aviso"] or 0))
    cur.execute(
        """SELECT * FROM saas_fatura WHERE academia_id = %s AND status = 'pendente'
             AND vencimento <= %s ORDER BY vencimento LIMIT 1""",
        (academia_id, limite))
    f = _decorar(cur.fetchone(), hoje)
    if not f:
        return None
    cur.execute("SELECT COUNT(*) AS n FROM saas_fatura WHERE academia_id = %s AND status = 'pendente' "
                "AND vencimento < %s", (academia_id, hoje))
    f["qtd_atrasadas"] = (cur.fetchone() or {}).get("n", 0)
    return f


def meios_da_conta(cfg_gateway, configurado):
    """Meios de pagamento que a conta recebedora tem configurados.
    `configurado(cfg, nome)` -> bool vem do financeiro (sabe ler cada gateway)."""
    return [g for g in GATEWAYS if configurado(cfg_gateway, g)]


def emitir(cur, fatura_id, emissor, pagador, hoje=None):
    """Emite (ou reaproveita) a cobrança da fatura na conta/meio configurados.

    `emissor(recebedora_id, gateway, fatura, pagador)` é quem fala com o gateway
    (blueprints/financeiro) e devolve {gateway, payment_id, boleto_url,
    pix_copia_cola}. Devolve a fatura atualizada (dict)."""
    hoje = hoje or date.today()
    cur.execute("""SELECT f.*, a.nome AS academia_nome FROM saas_fatura f
                   JOIN academias a ON a.id = f.academia_id WHERE f.id = %s""", (fatura_id,))
    f = cur.fetchone()
    if not f or f["status"] != "pendente":
        raise RuntimeError("Fatura não está em aberto.")
    cfg = config_academia(cur, f["academia_id"])
    if not cfg["academia_recebedora_id"]:
        raise RuntimeError("Conta de recebimento da assinatura não configurada.")
    mesma_conta = (f.get("recebedora_id") == cfg["academia_recebedora_id"]
                   and (cfg["gateway"] is None or f.get("gateway") == cfg["gateway"]))
    mesmo_valor = f.get("link_valor") is not None and float(f["link_valor"]) == float(f["valor"])
    if (f.get("link") or f.get("pix_copia_cola")) and mesma_conta and mesmo_valor:
        return f
    r = emissor(cfg["academia_recebedora_id"], cfg["gateway"], dict(f, vencimento=max(f["vencimento"], hoje)),
                pagador or {})
    cur.execute(
        """UPDATE saas_fatura SET link = %s, pix_copia_cola = %s, payment_id = %s, gateway = %s,
                  recebedora_id = %s, link_valor = %s, link_gerado_em = NOW() WHERE id = %s""",
        (r.get("boleto_url"), r.get("pix_copia_cola"), r.get("payment_id"), r.get("gateway"),
         cfg["academia_recebedora_id"], f["valor"], fatura_id))
    cur.execute("SELECT * FROM saas_fatura WHERE id = %s", (fatura_id,))
    return cur.fetchone()


def pix_da_conta(cur, academia_id, fatura=None):
    """PIX direto (chave da conta recebedora) para pagar por fora com comprovante.
    {chave, tipo, beneficiario, copia_cola, qr} ou None se a conta não tem chave."""
    recebedora = config_academia(cur, academia_id)["academia_recebedora_id"]
    if not recebedora:
        return None
    cur.execute("""SELECT nome, cidade, pix_chave, pix_tipo, pix_beneficiario, pix_cidade
                   FROM academias WHERE id = %s""", (recebedora,))
    a = cur.fetchone() or {}
    if not (a.get("pix_chave") or "").strip():
        return None
    from utils import pix_brcode
    beneficiario = a.get("pix_beneficiario") or a.get("nome") or "Unimaster"
    copia = pix_brcode.montar_brcode(a["pix_chave"], beneficiario, a.get("pix_cidade") or a.get("cidade") or "Recife",
                                     valor=(fatura or {}).get("valor"), tipo=a.get("pix_tipo"))
    if not copia:
        return None
    return {"chave": a["pix_chave"], "tipo": a.get("pix_tipo"), "beneficiario": beneficiario,
            "copia_cola": copia, "qr": pix_brcode.qrcode_base64(copia)}


def baixar(cur, fatura_id, valor=None, forma="InfinitePay", usuario_id=None):
    """Marca a fatura como paga. Idempotente: só mexe se estiver pendente.
    Devolve True se deu baixa agora."""
    cur.execute("SELECT valor, status FROM saas_fatura WHERE id = %s", (fatura_id,))
    f = cur.fetchone()
    if not f or f["status"] != "pendente":
        return False
    pago = valor if valor and valor > 0 else f["valor"]
    if float(pago) > float(f["valor"]):
        pago = f["valor"]
    cur.execute(
        """UPDATE saas_fatura SET status = 'pago', pago_em = %s, valor_pago = %s, forma = %s,
                  baixado_por = %s WHERE id = %s AND status = 'pendente'""",
        (datetime.now(), pago, forma, usuario_id, fatura_id))
    return bool(cur.rowcount)


def cancelar_futuras(cur, academia_id, hoje=None):
    """Ao desligar a assinatura: cancela o que está em aberto e ainda não venceu."""
    hoje = hoje or date.today()
    cur.execute("""UPDATE saas_fatura SET status = 'cancelado'
                   WHERE academia_id = %s AND status = 'pendente' AND vencimento >= %s""",
                (academia_id, hoje))
    return cur.rowcount or 0
