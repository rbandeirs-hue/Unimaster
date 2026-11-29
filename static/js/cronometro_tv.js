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
  // Pareada, a TV pergunta 2,5 vezes por segundo: um toque no celular chega
  // em até ~0,4 s. Depois de um comando ela responde logo, para o celular ver.
  var INTERVALO = 400, INTERVALO_SEM_PAR = 2000, INTERVALO_ERRO = 3000, DEPOIS_DE_COMANDO = 120;

  var el = {
    capa: document.getElementById('tvCapa'), parear: document.getElementById('tvParear'),
    esperando: document.getElementById('tvEsperando'), titulo: document.getElementById('tvEsperandoTitulo'),
    codigo: document.getElementById('tvCodigo'), codigoPequeno: document.getElementById('tvCodigoPequeno'),
    qr: document.getElementById('tvQr'), endereco: document.getElementById('tvEndereco'),
    som: document.getElementById('tvSom'), status: document.getElementById('tvStatus'),
    logo: document.getElementById('crLogo'), academia: document.getElementById('crAcademia'),
    menu: document.getElementById('tvMenu'), recentes: document.getElementById('tvRecentes'),
    recentesTitulo: document.getElementById('tvRecentesTitulo')
  };
  var CHAVE_REC = 'cronometro_tv_recentes';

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

  // ------------------------------------------------------------ cardápio
  // Os timers da academia em cartões; setas andam, OK inicia (como o
  // cardápio do Sensei Timer). O celular continua podendo mandar o treino.
  function lerRec() { try { return JSON.parse(localStorage.getItem(CHAVE_REC)) || []; } catch (e) { return []; } }
  function cartao(c) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'tv-cartao';
    b.setAttribute('data-chave', c.chave);
    [['tv-cartao__etq', c.categoria + ' · ' + c.tipo], ['tv-cartao__nome', c.nome],
     ['tv-cartao__resumo', c.resumo], ['tv-cartao__iniciar', '▶  Iniciar']].forEach(function (p) {
      var s = document.createElement('span');
      s.className = p[0]; s.textContent = p[1];
      b.appendChild(s);
    });
    return b;
  }
  function montarCardapio() {
    var itens = (academia && academia.cardapio) || [];
    el.menu.innerHTML = ''; el.recentes.innerHTML = '';
    itens.forEach(function (c) { el.menu.appendChild(cartao(c)); });
    var n = 0;
    lerRec().forEach(function (ch) {
      var c = itens.filter(function (x) { return x.chave === ch; })[0];
      if (c && n < 4) { el.recentes.appendChild(cartao(c)); n++; }
    });
    el.recentesTitulo.hidden = !n;
  }
  function focarCardapio() {
    if (el.esperando.hidden) return;
    var atual = document.activeElement;
    if (atual && atual.classList && atual.classList.contains('tv-cartao')) return;
    var p = el.esperando.querySelector('.tv-cartao');
    if (p) p.focus();
  }
  function escolher(b) {
    if (!sess || b.classList.contains('is-carregando')) return;
    var ch = b.getAttribute('data-chave');
    b.classList.add('is-carregando');
    post('/tv/modelo', { codigo: sess.codigo, token: sess.token, chave: ch }).then(function (d) {
      ultimo = Math.max(ultimo, d.id || 0);   // não carregar de novo quando o comando voltar na sincronização
      var rec = lerRec().filter(function (x) { return x !== ch; });
      rec.unshift(ch);
      try { localStorage.setItem(CHAVE_REC, JSON.stringify(rec.slice(0, 8))); } catch (e) { /* sem storage */ }
      window.Cronometro.carregar(d.modelo);
      montarCardapio();
      atualizarCapa();
    }).catch(function () {
      el.status.hidden = false;
    }).then(function () { b.classList.remove('is-carregando'); });
  }
  el.esperando.addEventListener('click', function (ev) {
    var b = ev.target.closest('.tv-cartao');
    if (b) escolher(b);
  });
  // Setas: vai para o cartão mais próximo naquela direção (grade de qualquer largura).
  function vizinho(origem, dx, dy) {
    var r0 = origem.getBoundingClientRect(), cx = r0.left + r0.width / 2, cy = r0.top + r0.height / 2, melhor = null, nota = Infinity;
    el.esperando.querySelectorAll('.tv-cartao').forEach(function (b) {
      if (b === origem) return;
      var r = b.getBoundingClientRect(), x = r.left + r.width / 2 - cx, y = r.top + r.height / 2 - cy;
      var ao = dx ? x * dx : y * dy, lado = dx ? Math.abs(y) : Math.abs(x);
      if (ao <= 1) return;
      var n = ao + lado * 3;
      if (n < nota) { nota = n; melhor = b; }
    });
    return melhor;
  }
  document.addEventListener('keydown', function (ev) {
    var k = ev.key;
    var noMenu = !el.capa.hidden && !el.esperando.hidden;
    if (noMenu) {
      var dir = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[k];
      if (!dir) return;
      ev.preventDefault();
      var at = document.activeElement;
      if (!at || !at.classList.contains('tv-cartao')) { focarCardapio(); return; }
      var v = vizinho(at, dir[0], dir[1]);
      if (v) { v.focus(); v.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }
      return;
    }
    // "Voltar" do controle com o timer parado: volta ao cardápio.
    if (k === 'Escape' || k === 'Backspace' || k === 'GoBack' || k === 'BrowserBack') {
      var e = window.Cronometro.estado();
      if (academia && e && !e.rodando) {
        ev.preventDefault();
        window.Cronometro.descarregar();
        atualizarCapa();
        focarCardapio();
      }
    }
  });

  function mostrarAcademia(a) {
    academia = a || null;
    montarCardapio();
    el.academia.textContent = a ? a.nome : '';
    if (a && a.logo) { el.logo.src = a.logo; el.logo.hidden = false; } else { el.logo.hidden = true; }
    if (!a) window.Cronometro.descarregar();   // desconectada: volta para o código
  }

  function atualizarCapa() {
    var temTreino = !!window.Cronometro.estado();
    el.capa.hidden = !!(academia && temTreino);
    el.parear.hidden = !!academia;
    el.esperando.hidden = !academia || temTreino;
    if (academia) el.titulo.textContent = 'Escolha o treino';
    el.som.hidden = window.Cronometro.somLiberado();
    el.capa.classList.toggle('tv-capa--menu', !el.esperando.hidden);
    if (!el.capa.hidden) setTimeout(focarCardapio, 0);
  }

  function agendar(ms) {
    clearTimeout(timer);
    timer = setTimeout(sincronizar, ms || (academia ? INTERVALO : INTERVALO_SEM_PAR));
  }

  // ------------------------------------------------------------ tela cheia pelo celular
  // O navegador só deixa ENTRAR em tela cheia com um gesto na própria TV;
  // comando vindo da rede não conta. Sair sempre funciona. Se a entrada for
  // recusada, a TV pede um OK no controle remoto e esse OK já entra.
  var pedirTelaCheia = false, aviso = document.getElementById('tvAviso');
  // Instalada como app (manifest com display "fullscreen"), a TV já está em
  // tela cheia por conta própria: nada a pedir.
  function comoApp() {
    return !!(window.matchMedia && (matchMedia('(display-mode: fullscreen)').matches ||
                                    matchMedia('(display-mode: standalone)').matches));
  }
  function emTelaCheia() { return comoApp() || !!(document.fullscreenElement || document.webkitFullscreenElement); }
  function entrarTelaCheia() {
    var r = document.documentElement;
    try {
      var p = r.requestFullscreen ? r.requestFullscreen() : (r.webkitRequestFullscreen ? r.webkitRequestFullscreen() : null);
      return p && p.then ? p : null;
    } catch (e) { return null; }
  }
  function mostrarAviso(sim) { pedirTelaCheia = sim; if (aviso) aviso.hidden = !sim; }
  function telaCheiaRemota() {
    if (comoApp()) return;
    if (emTelaCheia()) {
      (document.exitFullscreen || document.webkitExitFullscreen).call(document);
      return;
    }
    var p = entrarTelaCheia();
    if (p) p.then(function () { mostrarAviso(false); }, function () { mostrarAviso(true); });
    else setTimeout(function () { if (!emTelaCheia()) mostrarAviso(true); }, 400);
  }
  // Fase de captura: o OK que atende o pedido não pode também dar play/pausa.
  function atenderPedido(ev) {
    if (!pedirTelaCheia) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    mostrarAviso(false);
    entrarTelaCheia();
  }
  document.addEventListener('keydown', atenderPedido, true);
  document.addEventListener('pointerdown', atenderPedido, true);
  document.addEventListener('fullscreenchange', function () { if (emTelaCheia()) mostrarAviso(false); });

  function executar(c) {
    ultimo = Math.max(ultimo, c.id);
    if (c.acao === 'telacheia') { telaCheiaRemota(); return; }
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

  function estadoComTela() {
    var e = window.Cronometro.estado();
    if (e) { e.tela_cheia = emTelaCheia(); e.app = comoApp(); }
    return e;
  }

  function sincronizar() {
    post('/tv/sincronizar', {
      codigo: sess.codigo, token: sess.token, depois: ultimo,
      estado: estadoComTela(), academia_id: academia ? academia.id : null
    }).then(function (d) {
      online(true);
      if (Object.prototype.hasOwnProperty.call(d, 'academia')) mostrarAcademia(d.academia);
      var comandos = d.comandos || [];
      comandos.forEach(executar);
      atualizarCapa();
      agendar(comandos.length ? DEPOIS_DE_COMANDO : 0);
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

  // ------------------------------------------------------------ instalar como app
  var instalar = document.getElementById('tvInstalar'), dicaApp = document.getElementById('tvDicaApp'), pedidoInstalar = null;
  if (comoApp()) { if (dicaApp) dicaApp.hidden = true; }
  else if ('serviceWorker' in navigator) {
    // O mesmo service worker do site (push): basta ele existir para o navegador oferecer a instalação.
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () { /* sem SW: segue como página */ });
  }
  window.addEventListener('beforeinstallprompt', function (ev) {
    ev.preventDefault();
    pedidoInstalar = ev;
    if (instalar) {
      instalar.hidden = false;
      // Na tela do código não há cartões: o OK do controle já cai no botão.
      if (!el.parear.hidden) document.getElementById('tvInstalarBtn').focus();
    }
    if (dicaApp) dicaApp.hidden = true;
  });
  window.addEventListener('appinstalled', function () {
    if (instalar) instalar.hidden = true;
    if (dicaApp) dicaApp.hidden = true;
  });
  if (instalar) document.getElementById('tvInstalarBtn').addEventListener('click', function () {
    if (!pedidoInstalar) return;
    pedidoInstalar.prompt();
    pedidoInstalar.userChoice.then(function () { pedidoInstalar = null; instalar.hidden = true; });
  });

  abrir();
})();
