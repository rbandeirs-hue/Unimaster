/* Cronômetro na TV comandado pelo celular (blueprints/cronometro/tv.py).
 *
 * A TV guarda código e segredo no próprio navegador: recarregar a página
 * mantém o mesmo código e o treino que estava carregado. A cada consulta ela
 * conta o que está mostrando (o celular exibe isso) e recebe os comandos
 * novos. O cronômetro roda aqui; sem internet ele continua, só não recebe
 * comandos até a conexão voltar.
 */
(function () {
  'use strict';

  var CHAVE = 'cronometro_tv';
  var INTERVALO = 1000, INTERVALO_SEM_PAR = 2000, INTERVALO_ERRO = 3000;

  var el = {
    capa: document.getElementById('tvCapa'), parear: document.getElementById('tvParear'),
    esperando: document.getElementById('tvEsperando'), titulo: document.getElementById('tvEsperandoTitulo'),
    codigo: document.getElementById('tvCodigo'), codigoPequeno: document.getElementById('tvCodigoPequeno'),
    qr: document.getElementById('tvQr'), endereco: document.getElementById('tvEndereco'),
    som: document.getElementById('tvSom'), status: document.getElementById('tvStatus'),
    logo: document.getElementById('crLogo'), academia: document.getElementById('crAcademia')
  };

  function ler() { try { return JSON.parse(localStorage.getItem(CHAVE)) || {}; } catch (e) { return {}; } }
  function guardar(s) {
    try { localStorage.setItem(CHAVE, JSON.stringify({ codigo: s.codigo, token: s.token })); } catch (e) { /* sem storage */ }
  }

  var guardado = ler(), sess = null, ultimo = 0, academia = null, falhas = 0, timer = null;

  function post(url, corpo) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(corpo)
    }).then(function (r) {
      if (r.status === 410) { var e = new Error('expirada'); e.expirada = true; throw e; }
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    });
  }

  function online(ok) {
    falhas = ok ? 0 : falhas + 1;
    el.status.hidden = falhas < 2;
  }

  function mostrarAcademia(a) {
    academia = a || null;
    el.academia.textContent = a ? a.nome : '';
    if (a && a.logo) { el.logo.src = a.logo; el.logo.hidden = false; } else { el.logo.hidden = true; }
    if (!a) window.Cronometro.descarregar();   // desconectada: volta para o código
  }

  function atualizarCapa() {
    var temTreino = !!window.Cronometro.estado();
    el.capa.hidden = !!(academia && temTreino);
    el.parear.hidden = !!academia;
    el.esperando.hidden = !academia || temTreino;
    if (academia) el.titulo.textContent = 'Conectado — ' + academia.nome;
    el.som.hidden = window.Cronometro.somLiberado();
  }

  function agendar(ms) {
    clearTimeout(timer);
    timer = setTimeout(sincronizar, ms || (academia ? INTERVALO : INTERVALO_SEM_PAR));
  }

  function executar(c) {
    ultimo = Math.max(ultimo, c.id);
    if (c.acao === 'carregar' && c.dados) window.Cronometro.carregar(c.dados);
    else if (c.acao === 'desconectar') mostrarAcademia(null);
    else window.Cronometro.acao(c.acao, c.dados && c.dados.lado ? c.dados.lado : c.dados);
  }

  function abrir() {
    post('/tv/sessao', { codigo: guardado.codigo, token: guardado.token }).then(function (d) {
      sess = d; guardado = d; guardar(d);
      ultimo = d.ultimo_id || 0;
      el.codigo.textContent = d.codigo;
      el.codigoPequeno.textContent = d.codigo;
      el.qr.innerHTML = d.qr;
      el.endereco.textContent = d.endereco;
      mostrarAcademia(d.academia);
      if (d.academia && d.modelo) window.Cronometro.carregar(d.modelo);
      online(true);
      atualizarCapa();
      agendar();
    }).catch(function () {
      online(false);
      timer = setTimeout(abrir, INTERVALO_ERRO);
    });
  }

  function sincronizar() {
    post('/tv/sincronizar', {
      codigo: sess.codigo, token: sess.token, depois: ultimo,
      estado: window.Cronometro.estado(), academia_id: academia ? academia.id : null
    }).then(function (d) {
      online(true);
      if (Object.prototype.hasOwnProperty.call(d, 'academia')) mostrarAcademia(d.academia);
      (d.comandos || []).forEach(executar);
      atualizarCapa();
      agendar();
    }).catch(function (e) {
      if (e && e.expirada) { guardado = {}; abrir(); return; }
      online(false);
      agendar(INTERVALO_ERRO);
    });
  }

  // O primeiro gesto na TV liga o som e tenta a tela cheia.
  var primeiro = true;
  function gesto(ev) {
    if (primeiro && !(ev.key && /^f$/i.test(ev.key))) {
      primeiro = false;
      if (!document.fullscreenElement && !document.webkitFullscreenElement) window.Cronometro.acao('telacheia');
    }
    setTimeout(atualizarCapa, 300);
  }
  document.addEventListener('keydown', gesto);
  document.addEventListener('pointerdown', gesto);

  abrir();
})();
