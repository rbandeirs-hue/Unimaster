"""Calendário do aluno e do responsável. Mesmo blueprint do calendário."""
from flask import render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from config import get_db_connection
from datetime import datetime, date, timedelta
import mysql.connector.errors

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _hora_para_sort, bp_calendario,
)


def _filtro_modalidades_do_aluno(aluno_id):
    """(trecho SQL, params) com as modalidades do aluno, para o alias `e`."""
    try:
        from utils.multimodalidade import (modalidades_ids_do_aluno,
                                           filtro_eventos_por_modalidades)
        return filtro_eventos_por_modalidades("e", modalidades_ids_do_aluno(aluno_id))
    except Exception:
        return "", ()


@bp_calendario.route('/aluno')
@login_required
def aluno():
    """Visualização do calendário para alunos (somente leitura)."""
    # Busca academia do aluno
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    cur.execute("SELECT id, id_academia FROM alunos WHERE usuario_id = %s LIMIT 1", (current_user.id,))
    aluno = cur.fetchone()
    
    if not aluno or not aluno.get('id_academia'):
        flash('Você não está vinculado a nenhuma academia.', 'warning')
        cur.close()
        conn.close()
        return redirect(url_for('painel.home'))
    
    academia_id = aluno['id_academia']
    mes = request.args.get('mes', type=int, default=datetime.now().month)
    ano = request.args.get('ano', type=int, default=datetime.now().year)
    
    # Busca informações da academia
    cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
    academia = cur.fetchone()
    
    data_inicio_mes = date(ano, mes, 1)
    if mes == 12:
        data_fim_mes = date(ano + 1, 1, 1) - timedelta(days=1)
    else:
        data_fim_mes = date(ano, mes + 1, 1) - timedelta(days=1)
    
    # O aluno não escolhe recorte: ele vê o que é geral e o que é das
    # modalidades em que está matriculado. Sem matrícula conhecida, vê tudo.
    _trecho_al, _params_al = _filtro_modalidades_do_aluno(aluno['id'])

    try:
        # Busca eventos da academia
        cur.execute("""
            SELECT e.*, 
                   t.Nome as turma_nome
            FROM eventos e
            LEFT JOIN turmas t ON t.TurmaID = e.turma_id
            WHERE e.nivel = 'academia' AND e.nivel_id = %s
              AND e.recorrente = 0
              AND e.status = 'ativo'
              AND ((e.data_inicio BETWEEN %s AND %s) 
                   OR (e.data_fim IS NOT NULL AND e.data_fim >= %s AND e.data_inicio <= %s))
              """ + _trecho_al + """
            ORDER BY e.data_inicio, e.hora_inicio
        """, (academia_id, data_inicio_mes, data_fim_mes,
              data_inicio_mes, data_fim_mes) + tuple(_params_al))
        eventos_normais = cur.fetchall()
        
        # Busca eventos recorrentes (aulas das turmas do aluno)
        cur.execute("""
            SELECT e.*, 
                   t.Nome as turma_nome
            FROM eventos e
            JOIN turmas t ON t.TurmaID = e.turma_id
            JOIN aluno_turmas at ON at.TurmaID = t.TurmaID
            WHERE at.aluno_id = %s
              AND e.nivel = 'academia' AND e.nivel_id = %s
              AND e.recorrente = 1
              AND e.status = 'ativo'
            ORDER BY e.hora_inicio
        """, (aluno['id'], academia_id))
        eventos_recorrentes = cur.fetchall()
        
        # Busca exceções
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
        
    except mysql.connector.errors.ProgrammingError:
        flash('Sistema de calendário não está configurado.', 'warning')
        cur.close()
        conn.close()
        return redirect(url_for('painel.home'))
    
    cur.close()
    conn.close()
    
    # Expande eventos de múltiplos dias para aparecer em cada dia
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
    
    # Expande eventos recorrentes
    eventos_expandidos = []
    for evento in eventos_recorrentes:
        if not evento.get('dias_semana'):
            continue
        
        dias_permitidos = [int(d) for d in evento['dias_semana'].split(',') if d.strip()]
        
        data_atual = data_inicio_mes
        while data_atual <= data_fim_mes:
            dia_semana = data_atual.weekday()
            dia_semana_sistema = (dia_semana + 1) % 7
            
            if dia_semana_sistema in dias_permitidos:
                key_excecao = f"{evento['id']}_{data_atual}"
                excecao = excecoes_dict.get(key_excecao)
                
                if excecao and excecao['tipo'] == 'cancelamento':
                    data_atual += timedelta(days=1)
                    continue
                
                evento_dia = evento.copy()
                evento_dia['data_inicio'] = data_atual
                evento_dia['data_fim'] = data_atual
                
                if excecao and excecao.get('nova_hora_inicio'):
                    evento_dia['hora_inicio'] = excecao['nova_hora_inicio']
                    evento_dia['hora_fim'] = excecao['nova_hora_fim']
                
                eventos_expandidos.append(evento_dia)
            
            data_atual += timedelta(days=1)
    
    # Combina eventos
    todos_eventos = eventos_normais_expandidos + eventos_expandidos
    todos_eventos.sort(key=lambda x: (x['data_inicio'], _hora_para_sort(x.get('hora_inicio'))))
    
    # Agrupa por data
    eventos_por_data = {}
    for evento in todos_eventos:
        data_str = evento['data_inicio'].strftime('%Y-%m-%d') if isinstance(evento['data_inicio'], date) else str(evento['data_inicio'])
        if data_str not in eventos_por_data:
            eventos_por_data[data_str] = []
        eventos_por_data[data_str].append(evento)
    
    hoje_str = date.today().strftime('%Y-%m-%d')
    return render_template('calendario/aluno.html',
                          mes=mes,
                          ano=ano,
                          eventos_por_data=eventos_por_data,
                          academia=academia,
                          hoje_str=hoje_str)


@bp_calendario.route('/aluno-responsavel')
@login_required
def aluno_responsavel():
    """Calendário para responsável (eventos da academia do aluno selecionado)."""
    if not (current_user.has_role('responsavel') or current_user.has_role('admin')):
        flash('Acesso restrito aos responsáveis.', 'warning')
        return redirect(url_for('painel.home'))
    
    aluno_id = request.args.get('aluno_id', type=int)
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        cur.execute("""
            SELECT a.id, a.nome, a.id_academia
            FROM responsavel_alunos ra
            JOIN alunos a ON a.id = ra.aluno_id
            WHERE ra.usuario_id = %s AND a.ativo = 1
            ORDER BY a.nome
        """, (current_user.id,))
        alunos = cur.fetchall()
    except Exception:
        alunos = []
    
    if not alunos:
        flash('Nenhum aluno vinculado a este responsável.', 'warning')
        cur.close()
        conn.close()
        return redirect(url_for('painel.home'))
    
    if not aluno_id and len(alunos) == 1:
        return redirect(url_for('calendario.aluno_responsavel', aluno_id=alunos[0]['id']))
    
    if not aluno_id:
        cur.close()
        conn.close()
        return redirect(url_for('painel_responsavel.meu_perfil'))
    
    aluno = next((a for a in alunos if a['id'] == aluno_id), None)
    if not aluno or not aluno.get('id_academia'):
        flash('Aluno não encontrado ou sem academia vinculada.', 'warning')
        cur.close()
        conn.close()
        return redirect(url_for('painel_responsavel.meu_perfil'))
    
    academia_id = aluno['id_academia']
    mes = request.args.get('mes', type=int, default=datetime.now().month)
    ano = request.args.get('ano', type=int, default=datetime.now().year)
    
    cur.execute("SELECT nome FROM academias WHERE id = %s", (academia_id,))
    academia = cur.fetchone()
    
    data_inicio_mes = date(ano, mes, 1)
    if mes == 12:
        data_fim_mes = date(ano + 1, 1, 1) - timedelta(days=1)
    else:
        data_fim_mes = date(ano, mes + 1, 1) - timedelta(days=1)
    
    # Mesmo critério do calendário do aluno: geral + modalidades dele.
    _trecho_al, _params_al = _filtro_modalidades_do_aluno(aluno['id'])

    try:
        cur.execute("""
            SELECT e.*, t.Nome as turma_nome
            FROM eventos e
            LEFT JOIN turmas t ON t.TurmaID = e.turma_id
            WHERE e.nivel = 'academia' AND e.nivel_id = %s
              AND e.recorrente = 0 AND e.status = 'ativo'
              AND ((e.data_inicio BETWEEN %s AND %s) 
                   OR (e.data_fim IS NOT NULL AND e.data_fim >= %s AND e.data_inicio <= %s))
              """ + _trecho_al + """
            ORDER BY e.data_inicio, e.hora_inicio
        """, (academia_id, data_inicio_mes, data_fim_mes,
              data_inicio_mes, data_fim_mes) + tuple(_params_al))
        eventos_normais = cur.fetchall()
        
        cur.execute("""
            SELECT e.*, t.Nome as turma_nome
            FROM eventos e
            JOIN turmas t ON t.TurmaID = e.turma_id
            JOIN aluno_turmas at ON at.TurmaID = t.TurmaID
            WHERE at.aluno_id = %s AND e.nivel = 'academia' AND e.nivel_id = %s
              AND e.recorrente = 1 AND e.status = 'ativo'
            ORDER BY e.hora_inicio
        """, (aluno_id, academia_id))
        eventos_recorrentes = cur.fetchall()
        
        cur.execute("""
            SELECT ee.*, e.titulo, e.turma_id
            FROM eventos_excecoes ee
            JOIN eventos e ON e.id = ee.evento_id
            WHERE ee.data_excecao BETWEEN %s AND %s
        """, (data_inicio_mes, data_fim_mes))
        excecoes = cur.fetchall()
        excecoes_dict = {f"{e['evento_id']}_{e['data_excecao']}": e for e in excecoes}
    except mysql.connector.errors.ProgrammingError:
        flash('Sistema de calendário não está configurado.', 'warning')
        cur.close()
        conn.close()
        return redirect(url_for('painel.home'))
    
    cur.close()
    conn.close()
    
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
    
    eventos_expandidos = []
    for evento in eventos_recorrentes:
        if not evento.get('dias_semana'):
            continue
        dias_permitidos = [int(d) for d in evento['dias_semana'].split(',') if d.strip()]
        data_atual = data_inicio_mes
        while data_atual <= data_fim_mes:
            dia_semana_sistema = (data_atual.weekday() + 1) % 7
            if dia_semana_sistema in dias_permitidos:
                key_exc = f"{evento['id']}_{data_atual}"
                excecao = excecoes_dict.get(key_exc)
                if excecao and excecao['tipo'] == 'cancelamento':
                    data_atual += timedelta(days=1)
                    continue
                ev = evento.copy()
                ev['data_inicio'] = data_atual
                ev['data_fim'] = data_atual
                if excecao and excecao.get('nova_hora_inicio'):
                    ev['hora_inicio'] = excecao['nova_hora_inicio']
                    ev['hora_fim'] = excecao['nova_hora_fim']
                eventos_expandidos.append(ev)
            data_atual += timedelta(days=1)
    
    todos_eventos = eventos_normais_expandidos + eventos_expandidos
    todos_eventos.sort(key=lambda x: (x['data_inicio'], _hora_para_sort(x.get('hora_inicio'))))
    eventos_por_data = {}
    for evento in todos_eventos:
        data_str = evento['data_inicio'].strftime('%Y-%m-%d') if isinstance(evento['data_inicio'], date) else str(evento['data_inicio'])
        if data_str not in eventos_por_data:
            eventos_por_data[data_str] = []
        eventos_por_data[data_str].append(evento)
    
    hoje_str = date.today().strftime('%Y-%m-%d')
    return render_template('calendario/aluno_responsavel.html',
                          mes=mes, ano=ano, eventos_por_data=eventos_por_data,
                          academia=academia, aluno=aluno, alunos=alunos,
                          hoje_str=hoje_str)
