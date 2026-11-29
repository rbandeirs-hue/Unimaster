/* Cronômetro de treino — tela do tatame (templates/cronometro/tela.html).
 *
 * O tempo é medido pelo relógio do aparelho (performance.now), não somando
 * "1 segundo" a cada tique: TV fraca ou aba em segundo plano atrasam o tique,
 * não o treino. Ao trocar de etapa o excesso passa para a seguinte, então um
 * randori de 5 × 4 min não escorrega alguns segundos por round.
 *
 * window.Cronometro: carregar(cfg), acao(nome), estado(). A tela comum
 * carrega window.CRONOMETRO; a TV comandada pelo celular (cronometro_tv.js)
 * carrega o treino que chegar e repassa os comandos.
 */
(function () {
  'use strict';

  var FINAL_SEG = 10;          // últimos segundos do trabalho piscam em vermelho

  // ------------------------------------------------------------ som
  // Fora do treino: o navegador só libera áudio depois de um gesto na página,
  // e esse gesto tem de valer também para os treinos que vierem depois.
  var audio = null, mudo = false;
  try { mudo = localStorage.getItem('cronometro_mudo') === '1'; } catch (e) { /* sem storage */ }

  function destravarAudio() {
    if (!audio) {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (Ctx) audio = new Ctx();
    }
    if (audio && audio.state === 'suspended') audio.resume();
  }
  function bipe(freq, dur, atraso) {
    if (mudo || !audio) return;
    var t = audio.currentTime + (atraso || 0);
    var o = audio.createOscillator(), g = audio.createGain();
    o.type = 'square';
    o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(0.25, t + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g); g.connect(audio.destination);
    o.start(t); o.stop(t + dur + 0.02);
  }
  var SOM = {
    contagem: function () { bipe(880, 0.15); },
    trabalho: function () { bipe(1320, 0.7); },
    descanso: function () { bipe(660, 0.7); },
    preparacao: function () { bipe(880, 0.3); },
    fim: function () { bipe(990, 0.35); bipe(990, 0.35, 0.45); bipe(1320, 0.9, 0.9); }
  };

  // ------------------------------------------------------------ tela acesa
  var trava = null, querAcesa = false;
  function manterAcesa() {
    querAcesa = true;
    if (!('wakeLock' in navigator) || trava) return;
    navigator.wakeLock.request('screen').then(function (t) {
      trava = t;
      t.addEventListener('release', function () { trava = null; });
    }).catch(function () { /* recusado: segue sem */ });
  }
  function liberarTela() { querAcesa = false; if (trava) { trava.release(); trava = null; } }
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible' && querAcesa) manterAcesa();
  });

  // ------------------------------------------------------------ desenho
  var el = {
    etapa: document.getElementById('crEtapa'), tempo: document.getElementById('crTempo'),
    round: document.getElementById('crRound'), proximo: document.getElementById('crProximo'),
    falta: document.getElementById('crFalta'), barra: document.getElementById('crBarra'),
    play: document.getElementById('crPlay'), som: document.getElementById('crSom'),
    dica: document.getElementById('crDica'), controles: document.getElementById('crControles'),
    modelo: document.getElementById('crModelo')
  };

  function fmt(seg) {
    seg = Math.max(0, seg);
    var h = Math.floor(seg / 3600), m = Math.floor(seg % 3600 / 60), s = seg % 60;
    var ss = (s < 10 ? '0' : '') + s;
    if (h) return h + ':' + (m < 10 ? '0' : '') + m + ':' + ss;
    return m + ':' + ss;
  }
  function texto(n, t) { if (n && n.textContent !== t) n.textContent = t; }
  function fase(cls) {
    var b = document.body;
    ['is-preparacao', 'is-trabalho', 'is-descanso', 'is-final', 'is-pausado', 'is-fim'].forEach(function (c) {
      b.classList.toggle(c, c === cls);
    });
  }
  function mostrarSom() {
    if (!el.som) return;
    el.som.innerHTML = mudo ? '<i class="bi bi-volume-mute-fill"></i>' : '<i class="bi bi-volume-up-fill"></i>';
    el.som.setAttribute('aria-label', mudo ? 'Ligar som' : 'Desligar som');
  }

  // ------------------------------------------------------------ um treino
  function criar(C) {
    var PROGRESSIVO = C.modo === 'progressivo';
    var REP = C.repeticoes || 1;
    var ROTULO_ROUND = (C.etapas || []).filter(function (e) { return e.tipo === 'trabalho'; }).length > 1
      ? 'Volta' : 'Round';

    var SEQ = [];
    if (!PROGRESSIVO) {
      var etapas = C.etapas || [], ultimoTrabalho = -1;
      etapas.forEach(function (e, i) { if (e.tipo === 'trabalho') ultimoTrabalho = i; });
      if (C.preparacao > 0) SEQ.push({ nome: 'Prepare-se', seg: C.preparacao, tipo: 'preparacao', round: 0 });
      for (var r = 1; r <= REP; r++) {
        for (var i = 0; i < etapas.length; i++) {
          if (r === REP && i > ultimoTrabalho) break;   // sem descanso depois do último round
          SEQ.push({ nome: etapas[i].nome, seg: etapas[i].seg, tipo: etapas[i].tipo, round: r });
        }
      }
    }

    var idx = 0, rodando = false, terminado = false;
    var fimEm = 0;                                   // performance.now() do fim da etapa
    var restanteMs = SEQ.length ? SEQ[0].seg * 1000 : 0;
    var decorridoMs = 0, inicioEm = 0;               // modo progressivo
    var ultimoSegundo = null;

    function agora() { return performance.now(); }
    function restante() { return rodando ? Math.max(0, fimEm - agora()) : restanteMs; }
    function decorrido() { return rodando ? decorridoMs + (agora() - inicioEm) : decorridoMs; }

    function desenhar() {
      if (el.play) {
        el.play.innerHTML = rodando ? '<i class="bi bi-pause-fill"></i>' : '<i class="bi bi-play-fill"></i>';
        el.play.setAttribute('aria-label', rodando ? 'Pausar' : 'Iniciar');
      }
      texto(el.modelo, C.nome || '');
      if (PROGRESSIVO) {
        texto(el.etapa, rodando ? 'Cronômetro' : (decorridoMs ? 'Pausado' : 'Pronto'));
        texto(el.tempo, fmt(Math.floor(decorrido() / 1000)));
        texto(el.round, ''); texto(el.proximo, ''); texto(el.falta, '');
        el.barra.style.width = '0';
        fase(rodando ? 'is-trabalho' : 'is-pausado');
        return;
      }
      if (terminado) {
        texto(el.etapa, 'Fim do treino');
        texto(el.tempo, '0:00');
        texto(el.round, ''); texto(el.proximo, 'Aperte ▶ para recomeçar'); texto(el.falta, '');
        el.barra.style.width = '100%';
        fase('is-fim');
        return;
      }
      var e = SEQ[idx], ms = restante();
      var seg = Math.ceil(ms / 1000);
      texto(el.etapa, rodando || ms < e.seg * 1000 || idx > 0 ? e.nome : 'Pronto');
      texto(el.tempo, fmt(seg));
      texto(el.round, e.round && REP > 1 ? ROTULO_ROUND + ' ' + e.round + ' de ' + REP : '');
      var prox = SEQ[idx + 1];
      el.proximo.textContent = '';
      if (prox) {
        el.proximo.appendChild(document.createTextNode('Próximo: '));
        var b = document.createElement('b');
        b.textContent = prox.nome + ' ' + fmt(prox.seg);
        el.proximo.appendChild(b);
      } else {
        el.proximo.textContent = 'Última etapa';
      }
      var falta = ms / 1000;
      for (var i = idx + 1; i < SEQ.length; i++) falta += SEQ[i].seg;
      texto(el.falta, 'Faltam ' + fmt(Math.ceil(falta)));
      el.barra.style.width = (100 * (1 - ms / (e.seg * 1000))).toFixed(2) + '%';
      if (!rodando) fase('is-pausado');
      else if (e.tipo === 'trabalho' && seg <= FINAL_SEG && e.seg > FINAL_SEG) fase('is-final');
      else fase('is-' + e.tipo);
    }

    function entrar(i, sobraMs) {
      idx = i;
      var dur = SEQ[idx].seg * 1000;
      if (rodando) fimEm = agora() + dur - (sobraMs || 0);
      else restanteMs = dur;
      ultimoSegundo = null;
      (SOM[SEQ[idx].tipo] || SOM.trabalho)();
    }
    function terminar() {
      rodando = false; terminado = true;
      restanteMs = 0;
      SOM.fim();
      liberarTela();
      mostrarControles();
    }

    function tique() {
      if (rodando && !PROGRESSIVO) {
        var ms = fimEm - agora();
        var seg = Math.ceil(ms / 1000);
        if (seg !== ultimoSegundo) {
          ultimoSegundo = seg;
          if (seg >= 1 && seg <= 3) SOM.contagem();
        }
        if (ms <= 0) {
          if (idx + 1 < SEQ.length) entrar(idx + 1, -ms);
          else terminar();
        }
      }
      desenhar();
    }

    var acoes = {
      alternar: function () {
        destravarAudio();
        if (PROGRESSIVO) {
          if (rodando) { decorridoMs = decorrido(); rodando = false; liberarTela(); }
          else { inicioEm = agora(); rodando = true; manterAcesa(); SOM.trabalho(); }
          return;
        }
        if (terminado) acoes.reiniciar();
        if (rodando) {
          restanteMs = restante(); rodando = false; liberarTela();
        } else {
          var comecando = idx === 0 && restanteMs === SEQ[0].seg * 1000;
          fimEm = agora() + restanteMs; rodando = true; manterAcesa();
          if (comecando) (SOM[SEQ[0].tipo] || SOM.trabalho)();
        }
        if (el.dica) el.dica.classList.add('is-oculto');
      },
      pular: function () {
        if (PROGRESSIVO || terminado) return;
        destravarAudio();
        if (idx + 1 < SEQ.length) entrar(idx + 1); else terminar();
      },
      voltar: function () {
        if (PROGRESSIVO) return;
        destravarAudio();
        if (terminado) { terminado = false; entrar(SEQ.length - 1); return; }
        var passou = SEQ[idx].seg * 1000 - restante();
        entrar(passou > 3000 || idx === 0 ? idx : idx - 1);
      },
      mais30: function () {
        if (PROGRESSIVO || terminado) return;
        if (rodando) fimEm += 30000; else restanteMs += 30000;
      },
      reiniciar: function () {
        rodando = false; terminado = false; liberarTela();
        if (PROGRESSIVO) { decorridoMs = 0; return; }
        idx = 0; restanteMs = SEQ[0].seg * 1000; ultimoSegundo = null;
      }
    };

    function estado() {
      var e = PROGRESSIVO ? null : SEQ[idx];
      var cls = ['is-preparacao', 'is-trabalho', 'is-descanso', 'is-final', 'is-pausado', 'is-fim']
        .filter(function (c) { return document.body.classList.contains(c); })[0] || '';
      return {
        modelo: C.nome || '', etapa: el.etapa.textContent, tempo: el.tempo.textContent,
        round: el.round.textContent, proximo: el.proximo.textContent, falta: el.falta.textContent,
        rodando: rodando, terminado: terminado, fase: cls.replace('is-', ''),
        mudo: mudo, progressivo: PROGRESSIVO, etapa_idx: e ? idx : null
      };
    }

    var relogio = setInterval(tique, 100);
    desenhar();
    return {
      acoes: acoes, desenhar: desenhar, estado: estado, rodando: function () { return rodando; },
      parar: function () { clearInterval(relogio); rodando = false; liberarTela(); }
    };
  }

  // ------------------------------------------------------------ comandos
  var atual = null;
  var gerais = {
    som: function () {
      mudo = !mudo;
      try { localStorage.setItem('cronometro_mudo', mudo ? '1' : '0'); } catch (e) { /* sem storage */ }
      mostrarSom();
      if (!mudo) { destravarAudio(); SOM.contagem(); }
    },
    telacheia: function () {
      var d = document, r = d.documentElement;
      if (d.fullscreenElement || d.webkitFullscreenElement) {
        (d.exitFullscreen || d.webkitExitFullscreen).call(d);
      } else if (r.requestFullscreen) {
        r.requestFullscreen().catch(function () {});
      } else if (r.webkitRequestFullscreen) {
        r.webkitRequestFullscreen();
      }
    }
  };
  function acao(nome) {
    if (gerais[nome]) gerais[nome]();
    else if (atual && atual.acoes[nome]) atual.acoes[nome]();
    if (atual) atual.desenhar();
  }

  var ocultar = null;
  function mostrarControles() {
    if (!el.controles) return;
    el.controles.classList.remove('is-oculto');
    clearTimeout(ocultar);
    ocultar = setTimeout(function () {
      if (atual && atual.rodando()) el.controles.classList.add('is-oculto');
    }, 3000);
  }
  ['mousemove', 'touchstart', 'pointerdown'].forEach(function (ev) {
    document.addEventListener(ev, mostrarControles, { passive: true });
  });
  // Qualquer gesto na tela libera o som (na TV, um toque no OK do controle).
  ['keydown', 'pointerdown'].forEach(function (ev) {
    document.addEventListener(ev, destravarAudio, { passive: true });
  });

  if (el.controles) {
    el.controles.addEventListener('click', function (ev) {
      var b = ev.target.closest('[data-acao]');
      if (!b) return;
      acao(b.getAttribute('data-acao'));
      b.blur();        // espaço/OK voltam a ser "iniciar/pausar", não "clicar de novo"
    });
  }

  // Teclado e controle remoto da TV (setas, OK, play/pause).
  document.addEventListener('keydown', function (ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    var emControle = ev.target.closest && ev.target.closest('button, a, input, select');
    var k = ev.key;
    var nome = null;
    if (k === ' ' || k === 'Spacebar' || k === 'MediaPlayPause' || k === 'k' || k === 'K') nome = 'alternar';
    else if (k === 'Enter' && !emControle) nome = 'alternar';
    else if (k === 'ArrowRight' || k === 'MediaTrackNext') nome = 'pular';
    else if (k === 'ArrowLeft' || k === 'MediaTrackPrevious') nome = 'voltar';
    else if (k === 'ArrowUp') nome = 'mais30';
    else if (k === 'r' || k === 'R') nome = 'reiniciar';
    else if (k === 'm' || k === 'M') nome = 'som';
    else if (k === 'f' || k === 'F') nome = 'telacheia';
    mostrarControles();
    if (!nome || (!atual && !gerais[nome])) return;
    ev.preventDefault();
    if (emControle) ev.target.blur();
    acao(nome);
  });

  window.Cronometro = {
    carregar: function (cfg) {
      if (atual) atual.parar();
      atual = criar(cfg || {});
      mostrarControles();
    },
    descarregar: function () {
      if (atual) atual.parar();
      atual = null;
      fase('is-pausado');
    },
    acao: acao,
    estado: function () { return atual ? atual.estado() : null; },
    somLiberado: function () { return !!audio && audio.state === 'running'; }
  };

  mostrarSom();
  if (window.CRONOMETRO) window.Cronometro.carregar(window.CRONOMETRO);
})();
