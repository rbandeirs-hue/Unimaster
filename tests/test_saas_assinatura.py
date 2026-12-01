"""Assinatura do sistema: faturas automáticas, aviso de vencimento e baixa pelo webhook.

Roda contra o banco real numa academia de id negativo, criada e apagada a cada
execução.  Uso:  PYTHONPATH=. .venv/bin/python tests/test_saas_assinatura.py
"""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                      # noqa: E402
from config import get_db_connection     # noqa: E402
from utils import saas                   # noqa: E402

ACADEMIA = -9992
falhas = []


def checar(nome, cond, det=""):
    print(("  PASSOU  " if cond else "  FALHOU  ") + nome + (f"  [{det}]" if det and not cond else ""))
    if not cond:
        falhas.append(nome)


def limpar(cur):
    cur.execute("DELETE FROM saas_fatura WHERE academia_id = %s", (ACADEMIA,))
    cur.execute("DELETE FROM saas_assinatura WHERE academia_id = %s", (ACADEMIA,))
    cur.execute("DELETE FROM academias WHERE id = %s", (ACADEMIA,))


with app.app_context():
    c = get_db_connection()
    cur = c.cursor(dictionary=True)
    try:
        limpar(cur)
        cur.execute("INSERT INTO academias (id, nome) VALUES (%s, 'Academia teste SaaS')", (ACADEMIA,))
        cur.execute("INSERT INTO saas_assinatura (academia_id, valor, ativo, inicio) VALUES (%s, 99.90, 1, '2026-01-01')",
                    (ACADEMIA,))
        c.commit()

        # Dia 03/12: só a fatura de dezembro, vence 10/12; aviso ainda não (5 dias antes = 05/12).
        saas.garantir_faturas(cur, ACADEMIA, hoje=date(2026, 12, 3))
        cur.execute("SELECT competencia, vencimento, valor FROM saas_fatura WHERE academia_id=%s", (ACADEMIA,))
        fs = cur.fetchall()
        checar("cria só a fatura do mês", len(fs) == 1 and fs[0]["vencimento"] == date(2026, 12, 10), fs)
        checar("valor da assinatura", float(fs[0]["valor"]) == 99.90)
        checar("sem aviso 7 dias antes", saas.aviso(cur, ACADEMIA, hoje=date(2026, 12, 3)) is None)
        a = saas.aviso(cur, ACADEMIA, hoje=date(2026, 12, 6))
        checar("aviso 4 dias antes", a and a["dias"] == 4 and not a["atrasada"], a)

        # Dia 12/12: atrasada e já existe a de janeiro (próximo vencimento).
        saas.garantir_faturas(cur, ACADEMIA, hoje=date(2026, 12, 12))
        a = saas.aviso(cur, ACADEMIA, hoje=date(2026, 12, 12))
        checar("aviso de atraso", a and a["atrasada"] and a["vencimento"] == date(2026, 12, 10), a)
        cur.execute("SELECT COUNT(*) n FROM saas_fatura WHERE academia_id=%s", (ACADEMIA,))
        checar("gera a do mês seguinte após o vencimento", cur.fetchone()["n"] == 2)
        saas.garantir_faturas(cur, ACADEMIA, hoje=date(2026, 12, 12))
        cur.execute("SELECT COUNT(*) n FROM saas_fatura WHERE academia_id=%s", (ACADEMIA,))
        checar("idempotente", cur.fetchone()["n"] == 2)
        c.commit()

        # Baixa pelo webhook assinado (o mesmo caminho da InfinitePay)
        cur.execute("SELECT id FROM saas_fatura WHERE academia_id=%s AND competencia='2026-12-01'", (ACADEMIA,))
        fid = cur.fetchone()["id"]
        from blueprints.financeiro.routes import _assinatura_retorno
        cl = app.test_client()
        r = cl.post(f"/financeiro/webhook/infinitepay?k=x", json={"order_nsu": f"saas-{fid}", "paid_amount": 9990})
        c.commit()
        cur.execute("SELECT status FROM saas_fatura WHERE id=%s", (fid,))
        checar("webhook sem token não dá baixa", cur.fetchone()["status"] == "pendente")
        with app.test_request_context():
            k = _assinatura_retorno(f"saas-{fid}")
        r = cl.post(f"/financeiro/webhook/infinitepay?k={k}", json={"order_nsu": f"saas-{fid}", "paid_amount": 999999})
        c.commit()
        cur.execute("SELECT status, valor_pago, forma FROM saas_fatura WHERE id=%s", (fid,))
        f = cur.fetchone()
        checar("webhook assinado dá baixa", f["status"] == "pago" and f["forma"] == "InfinitePay", f)
        checar("valor pago limitado ao da fatura", float(f["valor_pago"]) == 99.90, f)
        checar("baixa de novo não faz nada", saas.baixar(cur, fid) is False)

        r = saas.resumo(cur, ACADEMIA, hoje=date(2026, 12, 12))
        checar("próximo vencimento é janeiro", r["proxima"] and r["proxima"]["vencimento"] == date(2027, 1, 10), r["proxima"])
        checar("sem aviso depois de pagar", saas.aviso(cur, ACADEMIA, hoje=date(2026, 12, 12)) is None)

        # Configuração própria da academia: dia 20 e aviso de 2 dias.
        cur.execute("UPDATE saas_assinatura SET dia_vencimento=20, dias_aviso=2 WHERE academia_id=%s", (ACADEMIA,))
        n = saas.realinhar_vencimentos(cur, ACADEMIA, hoje=date(2026, 12, 12))
        cur.execute("SELECT vencimento FROM saas_fatura WHERE academia_id=%s AND competencia='2027-01-01'", (ACADEMIA,))
        checar("dia próprio realinha a fatura em aberto", n == 1 and cur.fetchone()["vencimento"] == date(2027, 1, 20))
        checar("aviso próprio (2 dias)", saas.aviso(cur, ACADEMIA, hoje=date(2027, 1, 17)) is None
               and saas.aviso(cur, ACADEMIA, hoje=date(2027, 1, 18)) is not None)

        # Outro meio (ex.: Cora/Asaas): a baixa chega pelo payment_id da cobrança.
        cur.execute("UPDATE saas_fatura SET payment_id='inv_teste_saas', recebedora_id=14 "
                    "WHERE academia_id=%s AND competencia='2027-01-01'", (ACADEMIA,))
        c.commit()
        from blueprints.financeiro.routes import _achar_cobranca_por_payment_id, _baixar_cobranca_paga
        with app.test_request_context():
            achou = _achar_cobranca_por_payment_id("inv_teste_saas", "cora")
            checar("acha a fatura pelo payment_id, com a conta recebedora", achou[0] == "saas" and achou[2] == 14, achou)
            _baixar_cobranca_paga("saas", achou[1], 99.90, "Cora")
        c.commit()
        cur.execute("SELECT status, forma FROM saas_fatura WHERE id=%s", (achou[1],))
        f = cur.fetchone()
        checar("baixa pelo caminho comum dos gateways", f["status"] == "pago" and f["forma"] == "Cora", f)
        cur.execute("UPDATE saas_fatura SET status='pendente' WHERE id=%s", (achou[1],))

        n = saas.cancelar_futuras(cur, ACADEMIA, hoje=date(2026, 12, 12))
        checar("desligar cancela a futura", n == 1, n)
    finally:
        limpar(cur); c.commit(); cur.close(); c.close()

print("\nOK" if not falhas else f"\n{len(falhas)} falha(s)")
sys.exit(1 if falhas else 0)
