"""O webhook do Asaas só dá baixa no que a API do Asaas confirma.

A URL é pública. Antes, o corpo do POST bastava: `externalReference`
"assinatura-<aluno>" ou "grupo-<id>" quitava mensalidades sem prova nenhuma, e
um `payment.id` igual à referência de outro gateway ("mensalidade-<id>", que a
InfinitePay grava na mesma coluna) achava a cobrança e a baixava.

Agora a cobrança precisa existir, paga, na conta Asaas de uma academia nossa,
e o registro a baixar precisa ser dessa mesma academia. Valor e referência vêm
da API.

Nada aqui grava: as funções de baixa viram espiões e a consulta à API é
simulada.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_webhook_asaas_efi.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                      # noqa: E402
from config import get_db_connection                     # noqa: E402
# Os webhooks moram em rotas_gateways.py: é lá que os espiões entram.
from blueprints.financeiro import rotas_gateways as fin  # noqa: E402
from utils import asaas                                  # noqa: E402

_falhas = []


def checar(nome, condicao, detalhe=""):
    print(("  PASSOU  " if condicao else "  FALHOU  ") + nome
          + (f"  [{detalhe}]" if detalhe and not condicao else ""))
    if not condicao:
        _falhas.append(nome)


def _postar(corpo, confirmar):
    """POST com as baixas trocadas por espiões e a confirmação simulada."""
    chamadas = []
    nomes = ("_baixar_cobranca_paga", "_baixar_mensalidade_recorrente",
             "_baixar_matricula_paga", "_baixar_saas", "_asaas_confirmar_pagamento")
    orig = {n: getattr(fin, n) for n in nomes}
    fin._baixar_cobranca_paga = lambda *a, **k: chamadas.append(("grupo",) + a)
    fin._baixar_mensalidade_recorrente = lambda *a, **k: chamadas.append(("assinatura",) + a)
    fin._baixar_matricula_paga = lambda *a, **k: chamadas.append(("matricula", k))
    fin._baixar_saas = lambda *a, **k: chamadas.append(("saas",) + a)
    if confirmar is not None:
        fin._asaas_confirmar_pagamento = confirmar
    try:
        r = app.test_client().post("/financeiro/webhook/asaas", json=corpo)
        return r, chamadas
    finally:
        for n, f in orig.items():
            setattr(fin, n, f)


def _um_aluno():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, id_academia FROM alunos WHERE id_academia > 0 ORDER BY id LIMIT 1")
        return cur.fetchone()
    finally:
        conn.close()


def main():
    print("\nWebhook do Asaas: sem confirmação na API, nada de baixa\n")
    aluno = _um_aluno()

    # 1) O ataque antigo: referência de assinatura, nada na API.
    corpo = {"event": "PAYMENT_RECEIVED",
             "payment": {"id": "pay_inexistente_999", "value": 0.01,
                         "externalReference": f"assinatura-{aluno['id']}"}}
    r, ch = _postar(corpo, lambda pid: None)
    checar("assinatura forjada não baixa", ch == [], ch)
    checar("resposta 200 (não trava a fila do Asaas)", r.status_code == 200, r.status_code)

    # 2) Família forjada.
    corpo["payment"]["externalReference"] = "grupo-1"
    _, ch = _postar(corpo, lambda pid: None)
    checar("grupo forjado não baixa", ch == [], ch)

    # 3) Referência de outro gateway no lugar do id do Asaas.
    corpo = {"event": "PAYMENT_CONFIRMED", "payment": {"id": "mensalidade-999999", "value": 0.01}}
    _, ch = _postar(corpo, lambda pid: None)
    checar("id de outro gateway não baixa", ch == [], ch)

    # 4) Pago no Asaas, mas numa conta de outra academia.
    pago = {"id": "pay_ok_1", "status": "RECEIVED", "value": 10,
            "externalReference": f"assinatura-{aluno['id']}"}
    corpo = {"event": "PAYMENT_RECEIVED", "payment": {"id": "pay_ok_1"}}
    _, ch = _postar(corpo, lambda pid: (-9999, pago))
    checar("assinatura de aluno de outra academia não baixa", ch == [], ch)

    # 5) Caminho legítimo: valor e referência da API, não do POST.
    corpo = {"event": "PAYMENT_RECEIVED",
             "payment": {"id": "pay_ok_1", "value": 0.01, "externalReference": "assinatura-1"}}
    _, ch = _postar(corpo, lambda pid: (aluno["id_academia"], pago))
    checar("pagamento confirmado baixa uma vez", len(ch) == 1, ch)
    checar("usa aluno e valor da API", ch and ch[0][1:3] == (aluno["id"], 10), ch)

    # 6) A consulta real: id com caracteres estranhos nem chega à rede.
    with app.app_context():
        checar("id inválido recusado", fin._asaas_confirmar_pagamento("../x?y") is None)
        orig = asaas.AsaasClient.consultar_pagamento
        try:
            asaas.AsaasClient.consultar_pagamento = lambda self, pid: None
            checar("id que nenhuma conta conhece → None",
                   fin._asaas_confirmar_pagamento("pay_inexistente_999") is None)
            asaas.AsaasClient.consultar_pagamento = lambda self, pid: {"id": pid, "status": "PENDING"}
            checar("cobrança ainda não paga → None",
                   fin._asaas_confirmar_pagamento("pay_pendente") is None)
        finally:
            asaas.AsaasClient.consultar_pagamento = orig

    # 7) EFÍ: o mesmo princípio. Corpo com valor 0,01 e txid conhecido não baixa
    #    sem a API dizer CONCLUIDA; com a API, o valor é o da API.
    print("\nWebhook da EFÍ\n")
    chamadas = []
    orig = (fin._achar_cobranca_por_payment_id, fin._baixar_cobranca_paga,
            fin._baixar_matricula_paga, fin._efi_confirmar_pagamento)
    fin._achar_cobranca_por_payment_id = lambda txid, gw: ("mensalidade", 999999, aluno["id_academia"])
    fin._baixar_cobranca_paga = lambda *a, **k: chamadas.append(a)
    fin._baixar_matricula_paga = lambda *a, **k: chamadas.append(("matricula", k))
    try:
        corpo = {"pix": [{"txid": "abc123def456ghi789jkl012mno", "valor": "0.01"}]}
        fin._efi_confirmar_pagamento = lambda acad, txid: None
        app.test_client().post("/financeiro/webhook/efi/pix", json=corpo)
        checar("EFÍ sem confirmação não baixa", chamadas == [], chamadas)
        fin._efi_confirmar_pagamento = lambda acad, txid: 150.0
        app.test_client().post("/financeiro/webhook/efi/pix", json=corpo)
        checar("EFÍ confirmada baixa com o valor da API",
               chamadas == [("mensalidade", 999999, 150.0, "EFÍ")], chamadas)
        chamadas.clear()
        app.test_client().post("/financeiro/webhook/efi/pix", json={"pix": [{"txid": "../../x"}]})
        checar("EFÍ txid inválido ignorado", chamadas == [], chamadas)
    finally:
        (fin._achar_cobranca_por_payment_id, fin._baixar_cobranca_paga,
         fin._baixar_matricula_paga, fin._efi_confirmar_pagamento) = orig
    with app.app_context():
        checar("EFÍ: academia sem credenciais → None",
               fin._efi_confirmar_pagamento(aluno["id_academia"], "abc123def456ghi789jkl012mno") is None)

    print()
    if _falhas:
        print(f"FALHARAM {len(_falhas)}: {', '.join(_falhas)}")
        sys.exit(1)
    print("Todos os cenários passaram.")


if __name__ == "__main__":
    main()
