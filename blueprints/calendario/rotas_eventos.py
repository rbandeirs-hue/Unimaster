"""Eventos do calendário: novo, lista, cancelamento, exceção e aprovações.
Mesmo blueprint do calendário."""
from flask import render_template, request, redirect, url_for, flash, jsonify, session
from flask_login import login_required, current_user
from config import get_db_connection
from datetime import datetime
import mysql.connector.errors

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _ctx_shell, _get_nivel_gestao, _modalidades_ativas, bp_calendario,
)


def _modalidades_do_nivel(nivel, nivel_id):
    """O que a tela pode oferecer como modalidade de um lançamento."""
    if nivel == 'academia':
        try:
            from utils.multimodalidade import modalidades_da_academia
            return modalidades_da_academia(nivel_id)
        except Exception:
            return []
    return _modalidades_ativas()


def _modalidade_sugerida(nivel, nivel_id):
    """Pré-seleção do formulário: a modalidade em foco, quando há uma.

    Quem está olhando o jiu-jitsu quase sempre está criando algo de jiu-jitsu.
    Continua sendo só sugestão — dá para trocar para "todas" no próprio campo.
    """
    try:
        from utils.multimodalidade import contexto_id
        if nivel != 'academia':
            return None
        atual = contexto_id(nivel_id)
        return atual if atual in [m['id'] for m in _modalidades_do_nivel(nivel, nivel_id)] else None
    except Exception:
        return None


@bp_calendario.route('/evento/novo', methods=['GET', 'POST'])
@login_required
def novo_evento():
    """Criar novo evento."""
    nivel, nivel_id = _get_nivel_gestao()  # só equipe do nível altera o calendário
    
    if not nivel or not nivel_id:
        flash('Você não tem permissão para criar eventos.', 'warning')
        return redirect(url_for('painel.home'))
    
    if request.method == 'POST':
        titulo = request.form.get('titulo', '').strip()
        descricao = request.form.get('descricao', '').strip()
        data_inicio = request.form.get('data_inicio')
        data_fim = request.form.get('data_fim') or None
        hora_inicio = request.form.get('hora_inicio') or None
        hora_fim = request.form.get('hora_fim') or None
        tipo = request.form.get('tipo', 'evento')
        cor = request.form.get('cor', '#0d6efd')
        # Modalidade: vazio = lançamento geral, aparece em todos os recortes.
        # Validado contra a lista que a tela ofereceu — o campo é um <select>,
        # mas o POST é editável e quem valida é o servidor.
        modalidade_id = request.form.get('modalidade_id', type=int) or None
        if modalidade_id and modalidade_id not in [
                m['id'] for m in _modalidades_do_nivel(nivel, nivel_id)]:
            flash('Modalidade inválida para este nível.', 'warning')
            return redirect(url_for('calendario.novo_evento'))
        
        if not titulo or not data_inicio:
            flash('Título e data de início são obrigatórios.', 'warning')
            return redirect(url_for('calendario.novo_evento'))
        
        conn = get_db_connection()
        cur = conn.cursor()
        
        try:
            cur.execute("""
                INSERT INTO eventos
                (titulo, descricao, data_inicio, data_fim, hora_inicio, hora_fim,
                 tipo, nivel, nivel_id, criado_por_usuario_id, cor, modalidade_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (titulo, descricao, data_inicio, data_fim, hora_inicio, hora_fim,
                  tipo, nivel, nivel_id, current_user.id, cor, modalidade_id))
            
            evento_id = cur.lastrowid
            
            # Se for federação, cria aprovações para associações
            if nivel == 'federacao':
                cur.execute("SELECT id FROM associacoes WHERE id_federacao = %s", (nivel_id,))
                associacoes = cur.fetchall()
                for assoc in associacoes:
                    cur.execute("""
                        INSERT INTO eventos_aprovacoes
                        (evento_id, nivel_aprovador, nivel_aprovador_id)
                        VALUES (%s, 'associacao', %s)
                    """, (evento_id, assoc[0]))
            
            # Se for associação, cria aprovações para academias
            elif nivel == 'associacao':
                cur.execute("SELECT id FROM academias WHERE id_associacao = %s", (nivel_id,))
                academias = cur.fetchall()
                for acad in academias:
                    cur.execute("""
                        INSERT INTO eventos_aprovacoes
                        (evento_id, nivel_aprovador, nivel_aprovador_id)
                        VALUES (%s, 'academia', %s)
                    """, (evento_id, acad[0]))
            
            conn.commit()
            flash('Evento criado com sucesso!', 'success')
            return redirect(url_for('calendario.visualizar', nivel=nivel, nivel_id=nivel_id))
        
        except Exception as e:
            conn.rollback()
            flash(f'Erro ao criar evento: {str(e)}', 'danger')
        finally:
            cur.close()
            conn.close()
    
    return render_template('calendario/novo_evento.html', nivel=nivel, nivel_id=nivel_id,
                           modalidades=_modalidades_do_nivel(nivel, nivel_id),
                           modalidade_sugerida=_modalidade_sugerida(nivel, nivel_id),
                           **_ctx_shell(nivel, nivel_id))


@bp_calendario.route('/aprovacoes')
@login_required
def aprovacoes():
    """Lista de eventos pendentes de aprovação."""
    nivel, nivel_id = _get_nivel_gestao()  # só equipe do nível altera o calendário
    
    if not nivel or not nivel_id:
        flash('Você não tem permissão para aprovar eventos.', 'warning')
        return redirect(url_for('painel.home'))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Busca aprovações pendentes
        cur.execute("""
            SELECT ea.*, 
                   e.titulo, e.descricao, e.data_inicio, e.data_fim, 
                   e.hora_inicio, e.hora_fim, e.tipo, e.nivel as evento_nivel,
                   u.nome as criador_nome
            FROM eventos_aprovacoes ea
            JOIN eventos e ON e.id = ea.evento_id
            LEFT JOIN usuarios u ON u.id = e.criado_por_usuario_id
            WHERE ea.nivel_aprovador = %s AND ea.nivel_aprovador_id = %s
              AND ea.status = 'pendente'
            ORDER BY ea.criado_em DESC
        """, (nivel, nivel_id))
        aprovacoes_pendentes = cur.fetchall()
    except mysql.connector.errors.ProgrammingError:
        aprovacoes_pendentes = []
    
    cur.close()
    conn.close()
    
    return render_template('calendario/aprovacoes.html',
                          aprovacoes=aprovacoes_pendentes,
                          nivel=nivel,
                          nivel_id=nivel_id,
                          **_ctx_shell(nivel, nivel_id))


@bp_calendario.route('/aprovacoes/<int:aprovacao_id>/aprovar', methods=['POST'])
@login_required
def aprovar_evento(aprovacao_id):
    """Aprova um evento e replica para o nível da entidade."""
    nivel, nivel_id = _get_nivel_gestao()  # só equipe do nível altera o calendário
    
    if not nivel or not nivel_id:
        return jsonify({'success': False, 'error': 'Permissão negada'}), 403
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        # Busca aprovação
        cur.execute("""
            SELECT ea.*, e.*
            FROM eventos_aprovacoes ea
            JOIN eventos e ON e.id = ea.evento_id
            WHERE ea.id = %s AND ea.nivel_aprovador = %s AND ea.nivel_aprovador_id = %s
        """, (aprovacao_id, nivel, nivel_id))
        aprovacao = cur.fetchone()
        
        if not aprovacao:
            flash('Aprovação não encontrada.', 'warning')
            return redirect(url_for('calendario.aprovacoes'))
        
        # Atualiza aprovação
        cur.execute("""
            UPDATE eventos_aprovacoes
            SET status = 'aprovado', aprovado_em = NOW(), aprovado_por_usuario_id = %s
            WHERE id = %s
        """, (current_user.id, aprovacao_id))
        
        # Cria evento no calendário da entidade aprovadora (com evento_origem_id para cascata no cancelamento)
        evento_pai_id = aprovacao['evento_id']
        cur.execute("""
            INSERT INTO eventos
            (titulo, descricao, data_inicio, data_fim, hora_inicio, hora_fim,
             tipo, nivel, nivel_id, criado_por_usuario_id, cor, modalidade_id,
             origem_sincronizacao, evento_origem_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'aprovacao', %s)
        """, (
            aprovacao['titulo'],
            aprovacao['descricao'],
            aprovacao['data_inicio'],
            aprovacao['data_fim'],
            aprovacao['hora_inicio'],
            aprovacao['hora_fim'],
            aprovacao['tipo'],
            nivel,
            nivel_id,
            current_user.id,
            aprovacao.get('cor', '#0d6efd'),
            aprovacao.get('modalidade_id'),
            evento_pai_id
        ))
        novo_evento_id = cur.lastrowid
        
        # Registra o evento criado na aprovação (para cascata no cancelamento via eventos_aprovacoes)
        try:
            cur.execute("""
                UPDATE eventos_aprovacoes SET evento_criado_id = %s WHERE id = %s
            """, (novo_evento_id, aprovacao_id))
        except Exception:
            pass  # Coluna pode não existir em migrações antigas
        
        conn.commit()
        flash('Evento aprovado e adicionado ao seu calendário!', 'success')
    
    except Exception as e:
        conn.rollback()
        flash(f'Erro ao aprovar evento: {str(e)}', 'danger')
    finally:
        cur.close()
        conn.close()
    
    return redirect(url_for('calendario.aprovacoes'))


@bp_calendario.route('/aprovacoes/<int:aprovacao_id>/rejeitar', methods=['POST'])
@login_required
def rejeitar_evento(aprovacao_id):
    """Rejeita um evento."""
    nivel, nivel_id = _get_nivel_gestao()  # só equipe do nível altera o calendário
    
    if not nivel or not nivel_id:
        return jsonify({'success': False, 'error': 'Permissão negada'}), 403
    
    observacao = request.form.get('observacao', '').strip()
    
    conn = get_db_connection()
    cur = conn.cursor()
    
    try:
        cur.execute("""
            UPDATE eventos_aprovacoes
            SET status = 'rejeitado', 
                rejeitado_em = NOW(), 
                rejeitado_por_usuario_id = %s,
                observacao = %s
            WHERE id = %s AND nivel_aprovador = %s AND nivel_aprovador_id = %s
        """, (current_user.id, observacao, aprovacao_id, nivel, nivel_id))
        
        conn.commit()
        flash('Evento rejeitado.', 'info')
    except Exception as e:
        conn.rollback()
        flash(f'Erro ao rejeitar evento: {str(e)}', 'danger')
    finally:
        cur.close()
        conn.close()
    
    return redirect(url_for('calendario.aprovacoes'))


@bp_calendario.route('/eventos')
@login_required
def lista_eventos():
    """Lista eventos do calendário para gestores (com opção de cancelar)."""
    nivel, nivel_id = _get_nivel_gestao()  # só equipe do nível altera o calendário
    
    if not nivel or not nivel_id:
        flash('Você não tem permissão para gerenciar eventos.', 'warning')
        return redirect(url_for('painel.home'))
    
    # Federação, associação, academia e professor podem listar/gerenciar
    modo = session.get('modo_painel', 'academia')
    if modo not in ('federacao', 'associacao', 'academia', 'professor'):
        flash('Acesso restrito.', 'warning')
        return redirect(url_for('painel.home'))
    
    mes = request.args.get('mes', type=int)
    ano = request.args.get('ano', type=int, default=datetime.now().year)
    filtro = request.args.get('filtro', 'ativos')  # ativos | cancelados | todos
    # Mesma regra do calendário: sem `?modalidade=` vale o contexto do shell.
    modalidades_cal, modalidade_filtro = _modalidades_do_nivel(nivel, nivel_id), None
    try:
        from utils import multimodalidade as mm
        if 'modalidade' in request.args:
            modalidade_filtro = request.args.get('modalidade', type=int) or None
        else:
            modalidade_filtro = mm.contexto_id()
        if modalidade_filtro not in [m['id'] for m in modalidades_cal]:
            modalidade_filtro = None
    except Exception:
        modalidade_filtro = None
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        where_status = ""
        params = [nivel, nivel_id]
        if filtro == 'ativos':
            where_status = " AND e.status = 'ativo'"
        elif filtro == 'cancelados':
            where_status = " AND e.status = 'cancelado'"
        
        where_modalidade = ""
        if modalidade_filtro:
            try:
                from utils.multimodalidade import filtro_eventos_sql
                where_modalidade, _p_mod = filtro_eventos_sql(
                    "e", modalidade_id=modalidade_filtro)
                params.extend(_p_mod)
            except Exception:
                where_modalidade = ""
        
        where_extra = ""
        if mes and ano:
            where_extra = " AND MONTH(e.data_inicio) = %s AND YEAR(e.data_inicio) = %s"
            params.extend([mes, ano])
        elif ano:
            where_extra = " AND YEAR(e.data_inicio) = %s"
            params.append(ano)
        
        cur.execute(f"""
            SELECT e.id, e.titulo, e.descricao, e.data_inicio, e.data_fim,
                   e.hora_inicio, e.hora_fim, e.tipo, e.status, e.recorrente,
                   e.feriado_nacional, e.origem_sincronizacao, e.evento_origem_id,
                   t.Nome as turma_nome,
                   md.nome as modalidade_nome, md.cor as modalidade_cor
            FROM eventos e
            LEFT JOIN turmas t ON t.TurmaID = e.turma_id
            LEFT JOIN modalidade md ON md.id = e.modalidade_id
            WHERE e.nivel = %s AND e.nivel_id = %s {where_status} {where_modalidade} {where_extra}
            ORDER BY e.data_inicio DESC, e.hora_inicio
            LIMIT 200
        """, params)
        eventos = cur.fetchall()
        
        # Contexto (nome da fed/assoc/academia)
        contexto = {}
        if nivel == 'federacao':
            cur.execute("SELECT nome FROM federacoes WHERE id = %s", (nivel_id,))
            r = cur.fetchone()
            contexto = {'nome': r['nome'] if r else 'Federação'}
        elif nivel == 'associacao':
            cur.execute("SELECT nome FROM associacoes WHERE id = %s", (nivel_id,))
            r = cur.fetchone()
            contexto = {'nome': r['nome'] if r else 'Associação'}
        elif nivel == 'academia':
            cur.execute("SELECT nome FROM academias WHERE id = %s", (nivel_id,))
            r = cur.fetchone()
            contexto = {'nome': r['nome'] if r else 'Academia'}
    except mysql.connector.errors.ProgrammingError as e:
        eventos = []
        contexto = {'nome': ''}
    finally:
        cur.close()
        conn.close()
    
    return render_template('calendario/lista_eventos.html',
                          eventos=eventos, nivel=nivel, nivel_id=nivel_id,
                          contexto=contexto, mes=mes, ano=ano, filtro=filtro,
                          modalidades_cal=modalidades_cal,
                          modalidade_filtro=modalidade_filtro,
                          **_ctx_shell(nivel, nivel_id))


@bp_calendario.route('/evento/<int:evento_id>/cancelar', methods=['POST'])
@login_required
def cancelar_evento(evento_id):
    """Cancela evento e propaga para eventos derivados (academias que aderiram)."""
    nivel, nivel_id = _get_nivel_gestao()  # só equipe do nível altera o calendário
    
    if not nivel or not nivel_id:
        flash('Permissão negada.', 'warning')
        return redirect(url_for('painel.home'))
    
    motivo = request.form.get('motivo', '').strip()
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        cur.execute("SELECT id, titulo, nivel, nivel_id, status, feriado_nacional, tipo FROM eventos WHERE id = %s", (evento_id,))
        evento = cur.fetchone()
        
        if not evento:
            flash('Evento não encontrado.', 'warning')
            cur.close()
            conn.close()
            return redirect(url_for('calendario.lista_eventos'))
        
        if evento['nivel'] != nivel or evento['nivel_id'] != nivel_id:
            flash('Você não tem permissão para cancelar este evento.', 'warning')
            cur.close()
            conn.close()
            return redirect(url_for('calendario.lista_eventos'))
        
        if evento['status'] == 'cancelado':
            flash('Evento já está cancelado.', 'info')
            cur.close()
            conn.close()
            return redirect(url_for('calendario.lista_eventos'))
        
        if evento.get('feriado_nacional') or evento.get('tipo') == 'feriado':
            flash('Feriados nacionais não podem ser cancelados.', 'warning')
            cur.close()
            conn.close()
            return redirect(url_for('calendario.lista_eventos'))
        
        # Cancela em cascata: este evento + derivados (evento_origem_id) + eventos criados via aprovação
        ids_para_cancelar = [evento_id]
        processados = set()
        total_cancelados = 0
        
        # Inclui eventos criados por academias que aprovaram este evento (eventos_aprovacoes.evento_criado_id)
        try:
            cur.execute("""
                SELECT evento_criado_id as id FROM eventos_aprovacoes
                WHERE evento_id = %s AND status = 'aprovado' AND evento_criado_id IS NOT NULL
            """, (evento_id,))
            for row in cur.fetchall():
                if row['id']:
                    ids_para_cancelar.append(row['id'])
        except Exception:
            pass  # Coluna evento_criado_id pode não existir
        
        while ids_para_cancelar:
            eid = ids_para_cancelar.pop()
            if eid in processados:
                continue
            processados.add(eid)
            cur.execute("UPDATE eventos SET status = 'cancelado' WHERE id = %s AND status != 'cancelado'", (eid,))
            total_cancelados += cur.rowcount
            
            # Busca eventos derivados (criados por aprovação - evento_origem_id)
            cur.execute("SELECT id FROM eventos WHERE evento_origem_id = %s AND status = 'ativo'", (eid,))
            filhos = cur.fetchall()
            for r in filhos:
                if r['id'] and r['id'] not in processados:
                    ids_para_cancelar.append(r['id'])
        
        conn.commit()
        flash(f'Evento cancelado. {total_cancelados} registro(s) atualizado(s).', 'success')
    except Exception as e:
        conn.rollback()
        flash(f'Erro ao cancelar: {str(e)}', 'danger')
    finally:
        cur.close()
        conn.close()
    
    return redirect(url_for('calendario.lista_eventos'))


@bp_calendario.route('/evento/<int:evento_id>/excecao', methods=['GET', 'POST'])
@login_required
def criar_excecao(evento_id):
    """Cria exceção para evento recorrente (ex: cancelar aula em feriado)."""
    nivel, nivel_id = _get_nivel_gestao()  # só equipe do nível altera o calendário
    
    if not nivel or not nivel_id:
        flash('Você não tem permissão para criar exceções.', 'warning')
        return redirect(url_for('painel.home'))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    # Busca evento
    cur.execute("SELECT * FROM eventos WHERE id = %s", (evento_id,))
    evento = cur.fetchone()
    
    if not evento or evento['nivel'] != nivel or evento['nivel_id'] != nivel_id:
        flash('Evento não encontrado.', 'warning')
        cur.close()
        conn.close()
        return redirect(url_for('calendario.index'))
    
    if request.method == 'POST':
        data_excecao = request.form.get('data_excecao')
        tipo = request.form.get('tipo', 'cancelamento')
        motivo = request.form.get('motivo', '').strip()
        nova_hora_inicio = request.form.get('nova_hora_inicio') or None
        nova_hora_fim = request.form.get('nova_hora_fim') or None
        
        if not data_excecao:
            flash('Data da exceção é obrigatória.', 'warning')
            return redirect(url_for('calendario.criar_excecao', evento_id=evento_id))
        
        try:
            cur.execute("""
                INSERT INTO eventos_excecoes
                (evento_id, data_excecao, tipo, motivo, nova_hora_inicio, nova_hora_fim, criado_por_usuario_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (evento_id, data_excecao, tipo, motivo, nova_hora_inicio, nova_hora_fim, current_user.id))
            
            conn.commit()
            flash('Exceção criada com sucesso!', 'success')
            return redirect(url_for('calendario.visualizar', nivel=nivel, nivel_id=nivel_id))
        
        except mysql.connector.errors.IntegrityError:
            flash('Já existe uma exceção para esta data.', 'warning')
        except Exception as e:
            conn.rollback()
            flash(f'Erro ao criar exceção: {str(e)}', 'danger')
    
    cur.close()
    conn.close()
    
    return render_template('calendario/criar_excecao.html', evento=evento, nivel=nivel, nivel_id=nivel_id,
                           **_ctx_shell(nivel, nivel_id))
