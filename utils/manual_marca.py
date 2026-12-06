"""Conteúdo do manual da marca Unimaster (v1.0 · 2026).

Fonte: manual gerado no Lovable (Modelo A — Clássico Dojô). Fica em dados,
não no template, para a tela do admin e quem mais precisar (e-mail, PDF)
lerem a mesma paleta.
"""

VERSAO = "v1.0 · 2026"
SLOGAN = "Disciplina que organiza."
VERMELHO = "#E4001B"

SECOES = [
    ("essencia", "Essência"), ("logotipo", "Logotipo"), ("cores", "Cores"),
    ("tipografia", "Tipografia"), ("elementos", "Elementos gráficos"),
    ("componentes", "Componentes"), ("cobranding", "Co-branding"),
    ("aplicacoes", "Aplicações"), ("voz", "Tom de voz"),
]

ESSENCIA = [
    ("Propósito", "Devolver ao professor o tempo do tatame, tirando a burocracia das costas da academia."),
    ("Missão", "Organizar alunos, turmas, mensalidades e graduações das academias de artes marciais "
               "em um só lugar — no computador, no celular e na TV."),
    ("Visão", "Ser o padrão de gestão das academias e federações de judô do Brasil."),
]

VALORES = [
    ("Disciplina", "Processo claro, todo dia."),
    ("Respeito", "Ao aluno, ao professor, ao caminho."),
    ("Clareza", "Informação direta, sem enfeite."),
    ("Confiança", "Dado certo, dinheiro certo."),
    ("Evolução", "Faixa a faixa, versão a versão."),
]

SLOGANS = [
    "Disciplina que organiza.",
    "Do tatame à gestão.",
    "Sua academia, faixa preta em gestão.",
    "Menos papel. Mais treino.",
    "Gestão com respeito ao caminho.",
]

PERSONALIDADE = [("Esportiva", "Infantil"), ("Disciplinada", "Rígida"),
                 ("Séria", "Fria"), ("Direta", "Grosseira")]

CONCEITOS_LOGO = [
    (1, "Obi", "O “U” é o corpo; a faixa vermelha amarrada é o compromisso. "
               "Leitura forte em tamanho pequeno.", True),
    (2, "Ensō", "O círculo zen do dojô envolve o “U”. Mais elegante e tradicional.", False),
    (3, "Tatame", "Placas de tatame formam o “U”. Geométrico, ótimo para ícone de app e padrão.", False),
]

CORES_BASE = [
    ("Vermelho Unimaster", "#E4001B", "Ações principais, destaque, item ativo"),
    ("Preto Lateral", "#141414", "Barra lateral, menus, TV"),
    ("Preto Secundário", "#1D1D1D", "Hover e blocos da lateral"),
    ("Texto Principal", "#1C1C1C", "Títulos e corpo"),
    ("Texto Secundário", "#6B6862", "Legendas, rótulos"),
    ("Linhas", "#E6E4E0", "Bordas e divisores"),
    ("Fundo Off-white", "#FAF9F7", "Fundo das páginas"),
    ("Superfície", "#FFFFFF", "Cartões e modais"),
]
CORES_ESTADO = [
    ("Sucesso", "#198754", "Pago, presente, concluído"),
    ("Alerta", "#FFC107", "Em aberto, atenção"),
    ("Erro", "#DC3545", "Atrasado, falha"),
    ("Informação", "#0DCAF0", "Avisos neutros"),
]
CORES_MODALIDADE = [
    ("Judô", "#E4001B", "Modalidade principal"),
    ("Jiu-jitsu", "#1D4ED8", "Modalidade"),
    ("Ginástica", "#7C3AED", "Modalidade"),
]
FAIXAS = [
    ("Branca", ["#FFFFFF"]), ("Branca/Cinza", ["#FFFFFF", "#9CA3AF"]), ("Cinza", ["#9CA3AF"]),
    ("Cinza/Azul", ["#9CA3AF", "#1D4ED8"]), ("Azul", ["#1D4ED8"]), ("Amarela", ["#FACC15"]),
    ("Laranja", ["#F97316"]), ("Verde", ["#16A34A"]), ("Roxa", ["#7C3AED"]),
    ("Marrom", ["#7C4A1E"]), ("Preta", ["#111111"]),
]

FONTES = [
    ("Inter", "Interface", "'Inter', sans-serif"),
    ("Poppins", "Marketing", "'Poppins', sans-serif"),
    ("JetBrains Mono", "Números", "'JetBrains Mono', monospace"),
    ("Roboto Slab", "Impressos", "'Roboto Slab', serif"),
]
# (nível, especificação, família CSS, tamanho px, peso, exemplo)
HIERARQUIA = [
    ("H1", "48/56 · Poppins 800", "Poppins", 48, 800, "Gestão no ritmo do dojô"),
    ("H2", "36/44 · Poppins 700", "Poppins", 36, 700, "Exame de faixa"),
    ("H3", "28/36 · Inter 700", "Inter", 28, 700, "Turma Infantil — 18h"),
    ("H4", "22/30 · Inter 600", "Inter", 22, 600, "Mensalidades do mês"),
    ("H5", "18/26 · Inter 600", "Inter", 18, 600, "Ficha do aluno"),
    ("H6", "14/20 · Inter 600", "Inter", 14, 600, "Frequência"),
    ("Corpo", "16/24 · Inter 400", "Inter", 16, 400, "A chamada foi salva. 14 alunos presentes."),
    ("Legenda", "13/18 · Inter 400", "Inter", 13, 400, "Atualizado há 2 minutos"),
    ("Rótulo", "12/16 · Inter 500", "Inter", 12, 500, "Valor da mensalidade"),
    ("Número", "40 · JetBrains Mono 600", "JetBrains Mono", 40, 600, "R$ 150,00"),
]

FOTO_FAZER = ["Treino real, alunos da academia", "Luz natural de janela",
              "Suor, esforço, detalhe da faixa", "Judogi branco e azul como são"]
FOTO_EVITAR = ["Banco de imagem genérico e posado", "Filtros fortes e saturação",
               "Golpes de cinema e chutes de “karatê” fora de contexto",
               "Pessoas de terno apertando a mão"]

VOZ = [
    ("Botão", "Salvar chamada", "Clique aqui para efetuar o salvamento!!"),
    ("Mensagem de erro", "Não conseguimos salvar. Verifique a conexão e tente de novo.",
     "Erro 500: falha inesperada no servidor."),
    ("Cobrança no WhatsApp", "Olá, Marina! A mensalidade do Pedro vence dia 10. Pague pelo PIX no link abaixo.",
     "ATENÇÃO!!! Você está DEVENDO. Regularize URGENTE."),
    ("Boas-vindas", "Bem-vindo ao Dojô Kaizen. Seu primeiro treino é quinta, às 18h. Oss!",
     "Ebaaa 🥳🎉 Que demais ter você aqui com a gente!!!"),
]


def _rgb(hexa):
    h = hexa.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _cmyk(rgb):
    r, g, b = (c / 255 for c in rgb)
    k = 1 - max(r, g, b)
    if k >= 1:
        return (0, 0, 0, 100)
    return tuple(round(x * 100) for x in ((1 - r - k) / (1 - k), (1 - g - k) / (1 - k), (1 - b - k) / (1 - k), k))


def _lum(hexa):
    def canal(c):
        c /= 255
        return c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4
    r, g, b = (canal(c) for c in _rgb(hexa))
    return .2126 * r + .7152 * g + .0722 * b


def contraste(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + .05) / (lb + .05)


def cor(nome, hexa, uso):
    rgb = _rgb(hexa)
    cb, cp = contraste(hexa, "#FFFFFF"), contraste(hexa, "#141414")
    return {"nome": nome, "hex": hexa, "uso": uso, "rgb": rgb, "cmyk": _cmyk(rgb),
            "c_branco": cb, "c_preto": cp, "texto": "#FFFFFF" if cb >= cp else "#141414"}


def dados():
    return {
        "versao": VERSAO, "slogan": SLOGAN, "secoes": SECOES, "essencia": ESSENCIA,
        "valores": VALORES, "slogans": SLOGANS, "personalidade": PERSONALIDADE,
        "conceitos": CONCEITOS_LOGO,
        "cores_base": [cor(*c) for c in CORES_BASE],
        "cores_estado": [cor(*c) for c in CORES_ESTADO],
        "cores_modalidade": [cor(*c) for c in CORES_MODALIDADE],
        "faixas": FAIXAS, "fontes": FONTES, "hierarquia": HIERARQUIA,
        "foto_fazer": FOTO_FAZER, "foto_evitar": FOTO_EVITAR, "voz": VOZ,
    }
