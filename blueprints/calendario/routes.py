# ============================================================
# 🗓️ SISTEMA DE CALENDÁRIO HIERÁRQUICO
# ============================================================
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, session
from flask_login import login_required, current_user
from config import get_db_connection
from utils.upload_seguro import validar_upload, UploadInvalido
from datetime import datetime, date, timedelta
import mysql.connector.errors
import hashlib
import requests
import json
import re
import os

bp_calendario = Blueprint('calendario', __name__, url_prefix='/calendario')

# ============================================================
# 🔹 HELPERS
# ============================================================

MESES_PT = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
            'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro']


def _hora_txt(hora):
    """HH:MM a partir de time, timedelta ou string — os três aparecem no banco."""
    if hora is None:
        return ''
    if hasattr(hora, 'strftime'):
        return hora.strftime('%H:%M')
    texto = str(hora)
    return texto[:5] if len(texto) >= 5 else texto


def _hora_para_sort(hora):
    """Converte hora (time/timedelta/str) para string ordenável HH:MM."""
    if hora is None:
        return '00:00'
    if hasattr(hora, 'strftime'):
        return hora.strftime('%H:%M')
    if hasattr(hora, 'total_seconds'):
        s = int(hora.total_seconds())
        h, m = divmod(s // 60, 60)
        return f'{h:02d}:{m:02d}'
    s = str(hora)
    return s[:5] if len(s) >= 5 else '00:00'


def _modalidades_ativas():
    """Todas as modalidades do sistema, para federação e associação.

    Fora da academia não existe "modalidades desta academia": a federação vê a
    agenda de todas. A tabela tem poucas linhas e a consulta é barata.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, nome, cor FROM modalidade WHERE ativo = 1 ORDER BY nome")
        return cur.fetchall() or []
    except Exception:
        return []
    finally:
        cur.close()
        conn.close()


def _get_nivel_e_id_usuario():
    """Retorna o nível e ID do contexto atual do usuário baseado no modo_painel."""
    modo = session.get('modo_painel', 'academia')
    
    if modo == 'federacao' and current_user.id_federacao:
        return 'federacao', current_user.id_federacao
    elif modo == 'associacao' and current_user.id_associacao:
        return 'associacao', current_user.id_associacao
    elif modo in ('academia', 'professor'):
        # A academia em foco é a escolhida no topo do sistema (a sessão guarda,
        # depois de validar o acesso em academia.escolher). `id_academia` do
        # cadastro é só a reserva: com ele, o admin que trocou para outra
        # academia continuava vendo a agenda da academia fixa dele.
        aid = session.get('academia_gerenciamento_id') or current_user.id_academia
        if aid:
            return 'academia', aid
    elif modo == 'aluno':
        # Aluno vê calendário da sua academia
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT id, id_academia FROM alunos WHERE usuario_id = %s LIMIT 1", (current_user.id,))
        aluno = cur.fetchone()
        cur.close()
        conn.close()
        if aluno and aluno.get('id_academia'):
            return 'academia', aluno['id_academia']
    
    return None, None


# Quem é equipe de cada nível. Sem esta trava, o aluno (que cai no nível da
# academia dele) criava, cancelava e aprovava eventos do calendário da academia.
_PAPEIS_EQUIPE_NIVEL = {
    'federacao': ('gestor_federacao',),
    'associacao': ('gestor_associacao', 'gestor_federacao'),
    'academia': ('gestor_academia', 'professor', 'gestor_associacao', 'gestor_federacao'),
}


def _get_nivel_gestao():
    """(nivel, nivel_id) do contexto, só se o usuário for equipe desse nível.

    Para telas que alteram o calendário (criar, cancelar, aprovar, sincronizar).
    """
    nivel, nivel_id = _get_nivel_e_id_usuario()
    if not nivel or not nivel_id:
        return None, None
    if current_user.has_role('admin'):
        return nivel, nivel_id
    if session.get('modo_painel') in ('aluno', 'responsavel'):
        return None, None
    if any(current_user.has_role(p) for p in _PAPEIS_EQUIPE_NIVEL.get(nivel, ())):
        return nivel, nivel_id
    return None, None


def _pode_ver_nivel(nivel, nivel_id):
    """True se o usuário pertence ao nível pedido em ?nivel=&nivel_id=.

    Antes qualquer logado via o calendário de qualquer academia/associação só
    trocando a URL. Vale: o próprio contexto, academias às quais está ligado
    (equipe ou aluno) e as associações/federações acima delas.
    """
    if current_user.has_role('admin'):
        return True
    if nivel not in ('federacao', 'associacao', 'academia') or not nivel_id:
        return False
    if (nivel, nivel_id) == _get_nivel_e_id_usuario():
        return True
    from utils.alunos_academias import aluno_vinculado_a_academia
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        eh_equipe = any(current_user.has_role(p) for p in _PAPEIS_EQUIPE_NIVEL['academia'])
        cur.execute("SELECT id FROM alunos WHERE usuario_id = %s", (current_user.id,))
        alunos_ids = [r['id'] for r in cur.fetchall()]

        # Academias do usuário: vínculo de equipe e, como aluno, principal/adicional.
        academias = set()
        if eh_equipe:
            cur.execute("SELECT academia_id FROM usuarios_academias WHERE usuario_id = %s",
                        (current_user.id,))
            academias |= {r['academia_id'] for r in cur.fetchall()}
            if getattr(current_user, 'id_academia', None):
                academias.add(current_user.id_academia)
        if alunos_ids:
            cur.execute("""SELECT id_academia AS id FROM alunos WHERE id IN (%s)
                           UNION SELECT academia_id FROM alunos_academias WHERE aluno_id IN (%s)"""
                        % (','.join(['%s'] * len(alunos_ids)), ','.join(['%s'] * len(alunos_ids))),
                        tuple(alunos_ids) * 2)
            academias |= {r['id'] for r in cur.fetchall() if r['id']}

        associacoes = set()
        if current_user.has_role('gestor_associacao') and getattr(current_user, 'id_associacao', None):
            associacoes.add(current_user.id_associacao)
        if academias:
            cur.execute("SELECT DISTINCT id_associacao FROM academias WHERE id IN (%s)"
                        % ','.join(['%s'] * len(academias)), tuple(academias))
            associacoes |= {r['id_associacao'] for r in cur.fetchall() if r['id_associacao']}

        federacoes = set()
        if current_user.has_role('gestor_federacao') and getattr(current_user, 'id_federacao', None):
            federacoes.add(current_user.id_federacao)
        if associacoes:
            cur.execute("SELECT DISTINCT id_federacao FROM associacoes WHERE id IN (%s)"
                        % ','.join(['%s'] * len(associacoes)), tuple(associacoes))
            federacoes |= {r['id_federacao'] for r in cur.fetchall() if r['id_federacao']}

        if nivel == 'federacao':
            return nivel_id in federacoes
        if nivel == 'associacao':
            if nivel_id in associacoes:
                return True
            if federacoes and current_user.has_role('gestor_federacao'):
                cur.execute("SELECT 1 FROM associacoes WHERE id = %s AND id_federacao = %s",
                            (nivel_id, current_user.id_federacao))
                return cur.fetchone() is not None
            return False
        # nivel == 'academia'
        if eh_equipe and nivel_id in academias:
            return True
        if any(aluno_vinculado_a_academia(cur, a, nivel_id) for a in alunos_ids):
            return True
        # Gestor de associação/federação vê as academias abaixo dele.
        if current_user.has_role('gestor_associacao') and getattr(current_user, 'id_associacao', None):
            cur.execute("SELECT 1 FROM academias WHERE id = %s AND id_associacao = %s",
                        (nivel_id, current_user.id_associacao))
            if cur.fetchone():
                return True
        if current_user.has_role('gestor_federacao') and getattr(current_user, 'id_federacao', None):
            cur.execute("""SELECT 1 FROM academias ac
                           JOIN associacoes ass ON ass.id = ac.id_associacao
                           WHERE ac.id = %s AND ass.id_federacao = %s""",
                        (nivel_id, current_user.id_federacao))
            if cur.fetchone():
                return True
        return False
    finally:
        cur.close()
        conn.close()


def _academias_do_nivel():
    """Academias do nível em foco no calendário (federação, associação,
    academia ou a do aluno). Não é a regra de acesso geral
    (utils/academias_usuario): aqui o aluno também entra."""
    if current_user.has_role('admin'):
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT id FROM academias")
        academias = cur.fetchall()
        cur.close()
        conn.close()
        return [a['id'] for a in academias]
    
    nivel, nivel_id = _get_nivel_e_id_usuario()
    if nivel == 'federacao':
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        # academias não tem id_federacao: a federação vem pela associação.
        cur.execute("""SELECT ac.id FROM academias ac JOIN associacoes ass ON ass.id = ac.id_associacao
                       WHERE ass.id_federacao = %s""", (nivel_id,))
        academias = cur.fetchall()
        cur.close()
        conn.close()
        return [a['id'] for a in academias]
    elif nivel == 'associacao':
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT id FROM academias WHERE id_associacao = %s", (nivel_id,))
        academias = cur.fetchall()
        cur.close()
        conn.close()
        return [a['id'] for a in academias]
    elif nivel == 'academia':
        return [nivel_id] if nivel_id else []
    
    return []


def _ctx_shell(nivel=None, nivel_id=None):
    """Contexto que o `base_academia.html` consome: item ativo da lateral,
    seletor de academia do topo e nome no rodapé.

    Fora do modo academia (federação, associação) devolve `academia=None`; a
    lateral já esconde sozinha os itens que dependem de uma academia."""
    if nivel == 'academia' and nivel_id:
        academia_id = nivel_id
    else:
        academia_id = getattr(current_user, 'id_academia', None)

    ids = _academias_do_nivel() or []
    if academia_id and academia_id not in ids:
        ids = [academia_id] + ids
    if not ids:
        return {'academia': None, 'academias': [], 'academia_id': academia_id}

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, nome FROM academias WHERE id IN (%s) ORDER BY nome"
            % ",".join(["%s"] * len(ids)), tuple(ids))
        academias = cur.fetchall()
    except Exception:
        academias = []
    finally:
        cur.close()
        conn.close()

    if not academia_id and len(academias) == 1:
        academia_id = academias[0]['id']
    academia = next((a for a in academias if a['id'] == academia_id), None)
    return {'academia': academia, 'academias': academias, 'academia_id': academia_id}


# ============================================================
# 🔹 ROTAS PRINCIPAIS
# ============================================================

@bp_calendario.route('/')
@login_required
def index():
    """Hub do calendário baseado no nível do usuário."""
    modo = session.get('modo_painel', 'academia')
    
    # Responsável vai para calendário do aluno
    if modo == 'responsavel':
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute("""
                SELECT a.id FROM responsavel_alunos ra
                JOIN alunos a ON a.id = ra.aluno_id
                WHERE ra.usuario_id = %s AND a.ativo = 1 ORDER BY a.nome
            """, (current_user.id,))
            alunos = cur.fetchall()
        except Exception:
            alunos = []
        cur.close()
        conn.close()
        if alunos:
            return redirect(url_for('calendario.aluno_responsavel', aluno_id=alunos[0]['id']))
        flash('Nenhum aluno vinculado.', 'warning')
        return redirect(url_for('painel.home'))
    
    nivel, nivel_id = _get_nivel_e_id_usuario()
    
    if not nivel or not nivel_id:
        flash('Você não tem permissão para acessar o calendário.', 'warning')
        return redirect(url_for('painel.home'))
    
    modo = session.get('modo_painel', 'academia')
    
    # Redireciona para a visualização apropriada
    if modo in ['federacao', 'associacao', 'academia']:
        return redirect(url_for('calendario.visualizar', nivel=nivel, nivel_id=nivel_id))
    elif modo == 'professor':
        return redirect(url_for('calendario.visualizar', nivel='academia', nivel_id=nivel_id))
    elif modo == 'aluno':
        return redirect(url_for('calendario.aluno'))
    flash('Modo de visualização não reconhecido.', 'warning')
    return redirect(url_for('painel.home'))


@bp_calendario.route('/visualizar')
@login_required
def visualizar():
    """Visualização do calendário para gestores (federação, associação, academia, professor)."""
    nivel = request.args.get('nivel')
    nivel_id = request.args.get('nivel_id', type=int)
    mes = request.args.get('mes', type=int, default=datetime.now().month)
    ano = request.args.get('ano', type=int, default=datetime.now().year)
    
    # Validação de acesso
    nivel_usuario, nivel_id_usuario = _get_nivel_e_id_usuario()
    if not nivel_usuario or not nivel_id_usuario:
        flash('Você não tem permissão para acessar o calendário.', 'warning')
        return redirect(url_for('painel.home'))
    
    # Se não especificado, usa o nível do usuário
    if not nivel or not nivel_id:
        nivel = nivel_usuario
        nivel_id = nivel_id_usuario
    elif not _pode_ver_nivel(nivel, nivel_id):
        # nivel/nivel_id vêm da URL: só níveis aos quais o usuário pertence.
        flash('Você não tem permissão para ver este calendário.', 'warning')
        return redirect(url_for('calendario.visualizar'))

    # Busca eventos do mês
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    data_inicio_mes = date(ano, mes, 1)
    if mes == 12:
        data_fim_mes = date(ano + 1, 1, 1) - timedelta(days=1)
    else:
        data_fim_mes = date(ano, mes + 1, 1) - timedelta(days=1)
    
    # ------------------------------------------------- separação por modalidade
    # O calendário tem um filtro próprio, e não só o contexto global do shell:
    # o gestor costuma querer olhar a agenda de uma modalidade sem trocar o
    # contexto do sistema inteiro. Sem `?modalidade=` na URL, vale o contexto.
    # Com `?modalidade=` vazio, é uma escolha explícita por "todas".
    modalidades_cal, modalidade_filtro = [], None
    try:
        from utils import multimodalidade as mm
        if nivel == 'academia':
            modalidades_cal = mm.modalidades_da_academia(nivel_id)
        else:
            modalidades_cal = _modalidades_ativas()
        if 'modalidade' in request.args:
            modalidade_filtro = request.args.get('modalidade', type=int) or None
        else:
            modalidade_filtro = mm.contexto_id()
        if modalidade_filtro not in [m['id'] for m in modalidades_cal]:
            modalidade_filtro = None
        _trecho_ev, _params_ev = (
            mm.filtro_eventos_sql("e", modalidade_id=modalidade_filtro)
            if modalidade_filtro else ("", ()))
    except Exception:
        _trecho_ev, _params_ev = "", ()

    try:
        # Busca eventos normais (não recorrentes)
        cur.execute("""
            SELECT e.*, 
                   t.Nome as turma_nome,
                   u.nome as criador_nome,
                   md.nome as modalidade_nome,
                   md.cor  as modalidade_cor
            FROM eventos e
            LEFT JOIN turmas t ON t.TurmaID = e.turma_id
            LEFT JOIN usuarios u ON u.id = e.criado_por_usuario_id
            LEFT JOIN modalidade md ON md.id = e.modalidade_id
            WHERE e.nivel = %s AND e.nivel_id = %s
              AND e.recorrente = 0
              AND e.status = 'ativo'
              AND ((e.data_inicio BETWEEN %s AND %s) 
                   OR (e.data_fim IS NOT NULL AND e.data_fim >= %s AND e.data_inicio <= %s))
              """ + _trecho_ev + """
            ORDER BY e.data_inicio, e.hora_inicio
        """, (nivel, nivel_id, data_inicio_mes, data_fim_mes,
              data_inicio_mes, data_fim_mes) + tuple(_params_ev))
        eventos_normais = cur.fetchall()
        
        # Busca eventos recorrentes (aulas)
        cur.execute("""
            SELECT e.*, 
                   t.Nome as turma_nome,
                   u.nome as criador_nome,
                   md.nome as modalidade_nome,
                   md.cor  as modalidade_cor
            FROM eventos e
            LEFT JOIN turmas t ON t.TurmaID = e.turma_id
            LEFT JOIN usuarios u ON u.id = e.criado_por_usuario_id
            LEFT JOIN modalidade md ON md.id = e.modalidade_id
            WHERE e.nivel = %s AND e.nivel_id = %s
              AND e.recorrente = 1
              AND e.status = 'ativo'
              """ + _trecho_ev + """
            ORDER BY e.hora_inicio
        """, (nivel, nivel_id) + tuple(_params_ev))
        eventos_recorrentes = cur.fetchall()
        
        # Busca exceções de eventos recorrentes
        cur.execute("""
            SELECT ee.*, e.titulo, e.turma_id
            FROM eventos_excecoes ee
            JOIN eventos e ON e.id = ee.evento_id
            WHERE ee.data_excecao BETWEEN %s AND %s
        """, (data_inicio_mes, data_fim_mes))
        excecoes = cur.fetchall()
        excecoes_dict = {}
        for exc in excecoes:
            key = f"{exc['evento_id']}_{exc['data_excecao']}"
            excecoes_dict[key] = exc
        
        # Busca informações do contexto
        contexto = {}
        if nivel == 'federacao':
            cur.execute("SELECT nome FROM federacoes WHERE id = %s", (nivel_id,))
            fed = cur.fetchone()
            contexto = {'nome': fed['nome'] if fed else 'Federação'}
        elif nivel == 'associacao':
            cur.execute("SELECT nome FROM associacoes WHERE id = %s", (nivel_id,))
            assoc = cur.fetchone()
            contexto = {'nome': assoc['nome'] if assoc else 'Associação'}
        elif nivel == 'academia':
            cur.execute("SELECT nome FROM academias WHERE id = %s", (nivel_id,))
            acad = cur.fetchone()
            contexto = {'nome': acad['nome'] if acad else 'Academia'}
        
    except mysql.connector.errors.ProgrammingError:
        flash('Sistema de calendário não está configurado. Execute as migrações necessárias.', 'warning')
        return redirect(url_for('painel.home'))
    finally:
        cur.close()
        conn.close()
    
    # Expande eventos de múltiplos dias (data_inicio até data_fim) para aparecer em cada dia
    eventos_normais_expandidos = []
    for evento in eventos_normais:
        d_ini = evento['data_inicio']
        d_fim = evento.get('data_fim') or d_ini
        if isinstance(d_ini, str):
            d_ini = datetime.strptime(d_ini[:10], '%Y-%m-%d').date()
        if isinstance(d_fim, str):
            d_fim = datetime.strptime(d_fim[:10], '%Y-%m-%d').date() if d_fim else d_ini
        if d_fim < d_ini:
            d_fim = d_ini
        data_atual = max(d_ini, data_inicio_mes)
        fim_loop = min(d_fim, data_fim_mes)
        while data_atual <= fim_loop:
            ev = evento.copy()
            ev['data_inicio'] = data_atual
            ev['data_fim'] = d_fim
            eventos_normais_expandidos.append(ev)
            data_atual += timedelta(days=1)
    
    # Expande eventos recorrentes para o mês
    eventos_expandidos = []
    for evento in eventos_recorrentes:
        if not evento.get('dias_semana'):
            continue
        
        dias_permitidos = [int(d) for d in evento['dias_semana'].split(',') if d.strip()]
        
        data_atual = data_inicio_mes
        while data_atual <= data_fim_mes:
            dia_semana = data_atual.weekday()
            # Converte: Python usa 0=segunda, mas nosso sistema usa 0=domingo
            dia_semana_sistema = (dia_semana + 1) % 7
            
            if dia_semana_sistema in dias_permitidos:
                # Verifica se há exceção para este dia
                key_excecao = f"{evento['id']}_{data_atual}"
                excecao = excecoes_dict.get(key_excecao)
                
                if excecao and excecao['tipo'] == 'cancelamento':
                    data_atual += timedelta(days=1)
                    continue  # Pula este dia
                
                evento_dia = evento.copy()
                evento_dia['data_inicio'] = data_atual
                evento_dia['data_fim'] = data_atual
                
                # Se houver alteração de horário
                if excecao and excecao.get('nova_hora_inicio'):
                    evento_dia['hora_inicio'] = excecao['nova_hora_inicio']
                    evento_dia['hora_fim'] = excecao['nova_hora_fim']
                
                eventos_expandidos.append(evento_dia)
            
            data_atual += timedelta(days=1)
    
    # Combina todos os eventos
    todos_eventos = eventos_normais_expandidos + eventos_expandidos
    todos_eventos.sort(key=lambda x: (x['data_inicio'], _hora_para_sort(x.get('hora_inicio'))))
    
    # Agrupa eventos por data
    eventos_por_data = {}
    for evento in todos_eventos:
        data_str = evento['data_inicio'].strftime('%Y-%m-%d') if isinstance(evento['data_inicio'], date) else str(evento['data_inicio'])
        if data_str not in eventos_por_data:
            eventos_por_data[data_str] = []
        eventos_por_data[data_str].append(evento)
    
    hoje_str = date.today().strftime('%Y-%m-%d')

    # --------------------------------------------------------------- grade
    # A tela monta a grade a partir de `celulas`; a montagem fica aqui porque
    # o Jinja não tem calendário e a versão anterior calculava o primeiro dia
    # da semana com aritmética de congruência dentro do template.
    visao = request.args.get('visao', 'mes')
    if visao not in ('mes', 'lista'):
        visao = 'mes'
    tipo_filtro = request.args.get('tipo') or ''
    dia_filtro = request.args.get('dia', type=int)

    def _horario(ev):
        ini, fim = ev.get('hora_inicio'), ev.get('hora_fim')
        if not ini:
            return 'Dia inteiro'
        return f"{_hora_txt(ini)} – {_hora_txt(fim)}" if fim else _hora_txt(ini)

    def _item(ev):
        return {
            'id': ev.get('id'),
            'nome': ev.get('titulo'),
            'tipo': (ev.get('tipo') or 'evento'),
            'horario': _horario(ev),
            'cor': ev.get('cor'),
            # Sem modalidade o lançamento é geral — a tela mostra isso como
            # ausência de marca, não como uma marca "geral".
            'modalidade': ev.get('modalidade_nome'),
            'modalidade_cor': ev.get('modalidade_cor'),
        }

    primeiro = date(ano, mes, 1)
    ultimo_dia = (date(ano + (mes == 12), (mes % 12) + 1, 1) - timedelta(days=1)).day
    # weekday(): segunda=0. A grade começa no domingo, então o deslocamento é
    # (weekday + 1) % 7.
    vazias_inicio = (primeiro.weekday() + 1) % 7

    def _sem_repetidos(itens):
        """Tira do dia o que é o mesmo lançamento repetido.

        O calendário recebe uma linha por nível (associação + cada academia) e,
        quando a mesma competição é cadastrada duas vezes, uma linha por
        cadastro. Como a célula mostra no máximo dois itens, o dia inteiro
        ficava ocupado pelo mesmo evento repetido — foi o que aconteceu com o
        Festival de Judô, que apareceu duas vezes em todos os dias de agosto.
        Compara por nome + horário + tipo, não por id: os ids são diferentes
        justamente por serem cópias.
        """
        vistos, saida = set(), []
        for it in itens:
            chave = ((it.get('nome') or '').strip().lower(),
                     it.get('horario'), it.get('tipo'))
            if chave in vistos:
                continue
            vistos.add(chave)
            saida.append(it)
        return saida

    celulas = [{'dia': None, 'hoje': False, 'itens': []} for _ in range(vazias_inicio)]
    for dia in range(1, ultimo_dia + 1):
        data_str = '%04d-%02d-%02d' % (ano, mes, dia)
        itens = _sem_repetidos([_item(ev) for ev in eventos_por_data.get(data_str, [])
                                if not tipo_filtro or (ev.get('tipo') or 'evento') == tipo_filtro])
        celulas.append({'dia': dia, 'hoje': data_str == hoje_str, 'itens': itens})
    while len(celulas) % 7:
        celulas.append({'dia': None, 'hoje': False, 'itens': []})

    lancamentos = []
    for data_str in sorted(eventos_por_data.keys()):
        for ev in eventos_por_data[data_str]:
            if tipo_filtro and (ev.get('tipo') or 'evento') != tipo_filtro:
                continue
            item = _item(ev)
            item['data'] = ev.get('data_inicio')
            lancamentos.append(item)
    if dia_filtro:
        lancamentos = [l for l in lancamentos
                       if getattr(l['data'], 'day', None) == dia_filtro]

    return render_template('calendario/visualizar.html',
                          nivel=nivel,
                          nivel_id=nivel_id,
                          mes=mes,
                          ano=ano,
                          eventos_por_data=eventos_por_data,
                          contexto=contexto,
                          hoje_str=hoje_str,
                          menu_ativo='calendario',
                          visao=visao,
                          tipo_filtro=tipo_filtro,
                          dia_filtro=dia_filtro,
                          modalidades_cal=modalidades_cal,
                          modalidade_filtro=modalidade_filtro,
                          celulas=celulas,
                          lancamentos=lancamentos,
                          mes_label='%s de %s' % (MESES_PT[mes - 1], ano),
                          mes_ant=(mes - 1) or 12,
                          ano_ant=ano if mes > 1 else ano - 1,
                          mes_prox=(mes % 12) + 1,
                          ano_prox=ano if mes < 12 else ano + 1,
                          **_ctx_shell(nivel, nivel_id))


MESES_ABREV = {'JAN': 1, 'FEV': 2, 'MAR': 3, 'ABR': 4, 'MAI': 5, 'JUN': 6,
               'JUL': 7, 'AGO': 8, 'SET': 9, 'OUT': 10, 'NOV': 11, 'DEZ': 12}


# Rotas de rotas_sincronizacao.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_sincronizacao import (  # noqa: E402,F401
    _detectar_conflitos_aula_feriado, _extrair_eventos_do_pdf, _extrair_eventos_tabela_pdf,
    _parsear_dias_de_diashorario, _parsear_dias_evento, _parsear_horarios_de_diashorario,
    _sincronizar_eventos_da_sede, _sincronizar_feriados_nacionais,
    _sincronizar_turmas_como_eventos, conflitos_aula_feriado, resolver_conflito,
    sincronizar, sincronizar_feriados, sincronizar_pdf, sincronizar_sede,
    sincronizar_turmas,
)


# Rotas de rotas_aluno.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_aluno import (  # noqa: E402,F401
    _filtro_modalidades_do_aluno, aluno, aluno_responsavel,
)


# Rotas de rotas_eventos.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_eventos import (  # noqa: E402,F401
    _modalidade_sugerida, _modalidades_do_nivel, aprovacoes, aprovar_evento,
    cancelar_evento, criar_excecao, lista_eventos, novo_evento, rejeitar_evento,
)
