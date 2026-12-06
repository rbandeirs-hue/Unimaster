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
 *
 * cfg.tema traz a cara da academia (cor, professor, frases, fundo, som dos
 * bipes) e a música que toca junto com o timer; cfg.sequencia, quando vem,
 * é a aula inteira de uma playlist, já desdobrada pelo servidor.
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
  // Som dos bipes escolhido na Tela da TV: bipe clássico, gongo ou apito.
  var estiloSom = 'classico';
  function tom(tipo, freq, dur, t, pico) {
    var o = audio.createOscillator(), g = audio.createGain();
    o.type = tipo;
    o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(pico, t + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g); g.connect(audio.destination);
    o.start(t); o.stop(t + dur + 0.02);
    return o;
  }
  function bipe(freq, dur, atraso) {
    if (mudo || !audio) return;
    musica.abaixarPorUmInstante(dur + (atraso || 0));
    var t = audio.currentTime + (atraso || 0);
    if (estiloSom === 'gongo') {
      // Parcial grave + inarmônicos, com cauda longa: soa como metal batido.
      var base = freq / 3;
      tom('sine', base, dur * 3 + 0.6, t, 0.35);
      tom('sine', base * 2.76, dur * 2 + 0.3, t, 0.12);
      tom('sine', base * 5.4, dur + 0.2, t, 0.05);
    } else if (estiloSom === 'apito') {
      var o = tom('triangle', freq * 1.6, dur, t, 0.3);
      var lfo = audio.createOscillator(), lg = audio.createGain();
      lfo.frequency.value = 28; lg.gain.value = 60;
      lfo.connect(lg); lg.connect(o.frequency);
      lfo.start(t); lfo.stop(t + dur + 0.02);
    } else {
      tom('square', freq, dur, t, 0.25);
    }
  }
  var SOM = {
    contagem: function () { bipe(880, 0.15); },
    trabalho: function () { bipe(1320, 0.7); },
    descanso: function () { bipe(660, 0.7); },
    preparacao: function () { bipe(880, 0.3); },
    fim: function () { bipe(990, 0.35); bipe(990, 0.35, 0.45); bipe(1320, 0.9, 0.9); }
  };

  // ------------------------------------------------------------ música
  // Faixas da academia tocando junto com o timer. Toca só com o timer
  // correndo; no modo "trabalho" pausa no descanso. Abaixa nos bipes e nos
  // últimos segundos para o aviso não se perder.
  var musica = (function () {
    var player = new Audio(), faixas = [], i = 0, cfg = {}, ligada = true, vol = 0.6;
    var abaixadaAte = 0, final = false, querTocar = false, erros = 0;
    player.preload = 'auto';
    try { ligada = localStorage.getItem('cronometro_musica') !== '0'; } catch (e) { /* sem storage */ }

    function embaralhar(a) {
      for (var k = a.length - 1; k > 0; k--) {
        var j = Math.floor(Math.random() * (k + 1)), x = a[k]; a[k] = a[j]; a[j] = x;
      }
      return a;
    }
    function carregarFaixa() {
      if (!faixas.length) return;
      player.src = faixas[i].url;
    }
    function volumeAgora() {
      var baixo = cfg.abaixar !== false && (final || performance.now() < abaixadaAte);
      return Math.max(0, Math.min(1, vol * (baixo ? 0.25 : 1)));
    }
    function sync() {
      var deve = ligada && querTocar && faixas.length > 0;
      var v = volumeAgora();
      if (Math.abs(player.volume - v) > 0.01) player.volume = v;
      if (deve && player.paused) {
        if (!player.src) carregarFaixa();
        var pr = player.play();
        if (pr && pr.catch) pr.catch(function () { /* sem gesto ainda: tenta no próximo tique */ });
      } else if (!deve && !player.paused) {
        player.pause();
      }
    }
    function irPara(n) {
      if (!faixas.length) return;
      i = ((n % faixas.length) + faixas.length) % faixas.length;
      carregarFaixa();
      sync();
    }
    function proxima() { irPara(i + 1); }
    player.addEventListener('ended', function () { erros = 0; proxima(); });
    player.addEventListener('playing', function () { erros = 0; });
    player.addEventListener('error', function () {
      // Arquivo apagado ou corrompido: pula, sem ficar em laço se todos falharem.
      if (++erros < faixas.length) proxima();
    });

    return {
      configurar: function (m) {
        m = m || {};
        var novas = (m.faixas || []).slice();
        var mesma = JSON.stringify(novas.map(function (f) { return f.url; }).sort()) ===
                    JSON.stringify(faixas.map(function (f) { return f.url; }).sort());
        cfg = m;
        vol = (m.volume == null ? 60 : m.volume) / 100;
        if (!mesma) {
          faixas = m.aleatoria === false ? novas : embaralhar(novas);
          i = 0;
          player.pause();
          player.removeAttribute('src');
          if (faixas.length) carregarFaixa();
        }
        sync();
      },
      // fase: preparacao | trabalho | descanso | fim; ok = timer correndo
      situacao: function (fase, ok, emFinal) {
        final = !!emFinal;
        querTocar = ok && fase !== 'fim' && (cfg.quando === 'sempre' || fase === 'trabalho');
        sync();
      },
      abaixarPorUmInstante: function (seg) {
        abaixadaAte = Math.max(abaixadaAte, performance.now() + (seg + 0.25) * 1000);
        sync();
        setTimeout(sync, (seg + 0.3) * 1000);
      },
      alternar: function () {
        ligada = !ligada;
        try { localStorage.setItem('cronometro_musica', ligada ? '1' : '0'); } catch (e) { /* sem storage */ }
        sync();
      },
      proxima: proxima,
      // Faixa tocada há poucos segundos volta ao começo; senão, vai para a anterior.
      anterior: function () {
        if (player.currentTime > 4) { player.currentTime = 0; sync(); } else irPara(i - 1);
      },
      escolher: function (n) { n = parseInt(n, 10); if (n >= 1 && n <= faixas.length) irPara(n - 1); },
      volume: function (v) { vol = Math.max(0, Math.min(100, +v || 0)) / 100; cfg.volume = vol * 100; sync(); },
      tem: function () { return faixas.length > 0; },
      estado: function () {
        return {
          lista: cfg.lista || '', faixa: faixas.length ? faixas[i].titulo : '', n: faixas.length ? i + 1 : 0,
          total: faixas.length, ligada: ligada, tocando: !player.paused, volume: Math.round(vol * 100),
          // Títulos na ordem em que tocam, para o celular escolher (curtos: o estado tem limite).
          faixas: faixas.slice(0, 50).map(function (f) { return String(f.titulo || '').slice(0, 40); })
        };
      },
      parar: function () { querTocar = false; sync(); }
    };
  })();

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
  var $ = function (id) { return document.getElementById(id); };
  var el = {
    etapa: $('crEtapa'), tempo: $('crTempo'), round: $('crRound'), proximo: $('crProximo'),
    falta: $('crFalta'), segs: $('crSegs'), frase: $('crFrase'),
    play: $('crPlay'), som: $('crSom'), dica: $('crDica'), controles: $('crControles'),
    modelo: $('crModelo'), professor: $('crProfessor'), academia: $('crAcademia'), logo: $('crLogo'),
    fundo: $('crFundo'), musica: $('crMusica'), musicaTxt: $('crMusicaTxt'), btnMusica: $('crBtnMusica'),
    btnMusicaAnt: $('crBtnMusicaAnt'), btnMusicaProx: $('crBtnMusicaProx')
  };

  // ------------------------------------------------------------ estilo do timer
  var ESTILOS = ['barra', 'anel', 'cheio'];
  var estilo = 'barra';
  function mudarEstilo(e) {
    estilo = ESTILOS.indexOf(e) >= 0 ? e : 'barra';
    ESTILOS.forEach(function (x) { document.body.classList.toggle('estilo-' + x, x === estilo); });
  }
  // p: quanto da etapa já passou (0 a 1); anel e preenchimento acompanham.
  function progresso(p) {
    p = Math.max(0, Math.min(1, p || 0));
    var anel = document.getElementById('crAnel'), cheio = document.getElementById('crCheio');
    if (anel) anel.style.strokeDashoffset = (100 * (1 - p)).toFixed(2);
    if (cheio) cheio.style.height = (100 * p).toFixed(2) + '%';
  }
  mudarEstilo('barra');

  // ------------------------------------------------------------ tema da academia
  var tema = {};
  function rgb(hex) {
    var m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || '');
    return m ? [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)] : [228, 0, 27];
  }
  function aplicarTema(t) {
    tema = t || {};
    var c = rgb(tema.cor), r = document.documentElement.style;
    r.setProperty('--cr-cor', 'rgb(' + c.join(',') + ')');
    r.setProperty('--cr-brilho', 'rgba(' + c.join(',') + ',.38)');
    // Mesma cor clareada, para o rótulo ler bem sobre o preto.
    r.setProperty('--cr-cor-claro', 'rgb(' + c.map(function (x) { return Math.round(x + (255 - x) * 0.32); }).join(',') + ')');
    estiloSom = tema.som || 'classico';
    mudarEstilo(tema.estilo);
    if (tema.academia && el.academia) texto(el.academia, tema.academia);
    if (tema.logo && el.logo) { el.logo.src = tema.logo; el.logo.hidden = false; }
    texto(el.professor, tema.professor || '');
    if (el.fundo) {
      el.fundo.hidden = !tema.fundo;
      el.fundo.style.backgroundImage = tema.fundo ? 'url("' + tema.fundo + '")' : '';
    }
    musica.configurar(tema.musica);
    var temMusica = musica.tem();
    if (el.btnMusica) el.btnMusica.hidden = !temMusica;
    if (el.btnMusicaAnt) el.btnMusicaAnt.hidden = !temMusica;
    if (el.btnMusicaProx) el.btnMusicaProx.hidden = !temMusica;
  }
  function desenharMusica() {
    if (!el.musica) return;
    var m = musica.estado();
    el.musica.hidden = !m.total;
    if (!m.total) return;
    texto(el.musicaTxt, !m.ligada ? 'Música desligada'
      : (m.tocando ? (m.faixa || 'faixa') + ' · ' + m.n + '/' + m.total : 'Música em pausa'));
  }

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
    if (C.sequencia) {
      SEQ = C.sequencia.slice();
      ROTULO_ROUND = null;
    } else if (!PROGRESSIVO) {
      var etapas = C.etapas || [], ultimoTrabalho = -1;
      etapas.forEach(function (e, i) { if (e.tipo === 'trabalho') ultimoTrabalho = i; });
      if (C.preparacao > 0) SEQ.push({ nome: 'Prepare-se', seg: C.preparacao, tipo: 'preparacao', round: 0, rounds: REP });
      for (var r = 1; r <= REP; r++) {
        for (var i = 0; i < etapas.length; i++) {
          if (r === REP && i > ultimoTrabalho) break;   // sem descanso depois do último round
          SEQ.push({ nome: etapas[i].nome, seg: etapas[i].seg, tipo: etapas[i].tipo, round: r, rounds: REP });
        }
      }
    }

    var BLOCOS = C.blocos_nomes || [];
    var FRASES = (tema.frases || []).slice();

    // Barra de etapas: um pedaço por etapa, do tamanho do seu tempo. Treino
    // muito longo (playlist grande) vira uma barra só, senão some de tão fina.
    var segs = [];
    if (el.segs) {
      el.segs.innerHTML = '';
      var porEtapa = SEQ.length > 0 && SEQ.length <= 60;
      (porEtapa ? SEQ : [{ seg: 1, tipo: 'trabalho' }]).forEach(function (e) {
        var i = document.createElement('i');
        i.style.flex = String(e.seg);
        i.style.setProperty('--cor', e.tipo === 'descanso' ? 'var(--cr-descanso)'
          : (e.tipo === 'preparacao' ? 'var(--cr-prep)' : 'var(--cr-cor)'));
        i.appendChild(document.createElement('b'));
        el.segs.appendChild(i);
        segs.push(i);
      });
      el.segs.hidden = PROGRESSIVO;
    }
    function desenharSegs(ms) {
      if (!segs.length || PROGRESSIVO) return;
      if (segs.length === 1) {
        var total = 0, feito = 0;
        SEQ.forEach(function (e, i) { total += e.seg; if (i < idx) feito += e.seg; });
        if (!terminado && SEQ[idx]) feito += SEQ[idx].seg - ms / 1000;
        segs[0].firstChild.style.width = (terminado ? 100 : 100 * feito / (total || 1)).toFixed(2) + '%';
        return;
      }
      segs.forEach(function (s, i) {
        var feito = terminado || i < idx;
        s.classList.toggle('is-feito', feito);
        s.firstChild.style.width = feito ? '0' : (i === idx ? (100 * (1 - ms / (SEQ[i].seg * 1000))).toFixed(2) + '%' : '0');
      });
    }
    function rotuloRound(e) {
      if (!e.round || (e.rounds || REP) <= 1) return '';
      return (e.rotulo || ROTULO_ROUND || 'Round') + ' ' + e.round + ' de ' + (e.rounds || REP);
    }
    function fraseDa(e) {
      if (!FRASES.length || !e || (e.tipo !== 'descanso' && e.tipo !== 'preparacao')) return '';
      return '“' + FRASES[idx % FRASES.length] + '”';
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
      desenharMusica();
      if (PROGRESSIVO) {
        texto(el.modelo, C.nome || '');
        texto(el.etapa, rodando ? 'Cronômetro' : (decorridoMs ? 'Pausado' : 'Pronto'));
        texto(el.tempo, fmt(Math.floor(decorrido() / 1000)));
        texto(el.round, ''); texto(el.proximo, ''); texto(el.falta, ''); texto(el.frase, '');
        fase(rodando ? 'is-trabalho' : 'is-pausado');
        progresso(decorrido() / 1000 % 60 / 60);   // livre: o anel dá a volta a cada minuto
        musica.situacao('trabalho', rodando, false);
        return;
      }
      if (terminado) {
        texto(el.modelo, C.nome || '');
        texto(el.etapa, 'Fim do treino');
        texto(el.tempo, '0:00');
        texto(el.round, ''); texto(el.proximo, 'Aperte ▶ para recomeçar'); texto(el.falta, '');
        texto(el.frase, FRASES.length ? '“' + FRASES[FRASES.length - 1] + '”' : '');
        desenharSegs(0);
        progresso(1);
        fase('is-fim');
        musica.situacao('fim', false, false);
        return;
      }
      var e = SEQ[idx], ms = restante();
      var seg = Math.ceil(ms / 1000);
      texto(el.modelo, BLOCOS.length > 1 && e.bloco
        ? (C.nome || '') + ' · bloco ' + e.bloco + ' de ' + BLOCOS.length + ': ' + BLOCOS[e.bloco - 1]
        : (C.nome || ''));
      var naoComecou = !rodando && idx === 0 && ms >= e.seg * 1000;
      texto(el.etapa, e.nome);
      texto(el.tempo, fmt(seg));
      texto(el.round, rotuloRound(e));
      texto(el.frase, naoComecou ? 'Aperte ▶ ou OK para começar' : fraseDa(e));
      var prox = SEQ[idx + 1];
      el.proximo.textContent = '';
      if (prox) {
        el.proximo.appendChild(document.createTextNode('Próximo: '));
        var b = document.createElement('b');
        var r = rotuloRound(prox);
        b.textContent = prox.tipo === 'trabalho'
          ? (r ? r + ' · ' : '') + prox.nome + ' ' + fmt(prox.seg)
          : prox.nome.toLowerCase() + ' ' + fmt(prox.seg);
        el.proximo.appendChild(b);
      } else {
        el.proximo.textContent = 'Última etapa';
      }
      var falta = ms / 1000;
      for (var i = idx + 1; i < SEQ.length; i++) falta += SEQ[i].seg;
      el.falta.textContent = '';
      el.falta.appendChild(document.createTextNode('Faltam '));
      var fb = document.createElement('b');
      fb.textContent = fmt(Math.ceil(falta));
      el.falta.appendChild(fb);
      desenharSegs(ms);
      progresso(1 - ms / (e.seg * 1000));
      var emFinal = e.tipo === 'trabalho' && seg <= FINAL_SEG && e.seg > FINAL_SEG;
      fase(rodando && emFinal ? 'is-final' : 'is-' + e.tipo);
      document.body.classList.toggle('is-pausado', !rodando);
      musica.situacao(e.tipo, rodando, rodando && emFinal);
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
      musica.parar();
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
        mudo: mudo, progressivo: PROGRESSIVO, etapa_idx: e ? idx : null, musica: musica.estado(),
        // Para o celular contar sozinho entre uma consulta e outra (sentido -1 regressivo, +1 progressivo).
        relogio: PROGRESSIVO ? { ms: Math.round(decorrido()), sentido: 1 }
          : { ms: terminado ? 0 : Math.round(restante()), sentido: -1 },
        falta_ms: PROGRESSIVO || terminado ? null : Math.round(restante() + SEQ.slice(idx + 1).reduce(function (t, x) { return t + x.seg * 1000; }, 0))
      };
    }

    var relogio = setInterval(tique, 100);
    desenhar();
    return {
      acoes: acoes, desenhar: desenhar, estado: estado, rodando: function () { return rodando; },
      parar: function () { clearInterval(relogio); rodando = false; liberarTela(); musica.parar(); }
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
    musica: function () { destravarAudio(); musica.alternar(); },
    musica_proxima: function () { destravarAudio(); musica.proxima(); },
    musica_anterior: function () { destravarAudio(); musica.anterior(); },
    musica_faixa: function (d) { destravarAudio(); musica.escolher(d && d.n != null ? d.n : d); },
    estilo: function () { mudarEstilo(ESTILOS[(ESTILOS.indexOf(estilo) + 1) % ESTILOS.length]); },
    musica_lista: function (d) { if (d && d.musica) { tema.musica = d.musica; musica.configurar(d.musica); } },
    volume: function (d) { musica.volume(d && d.valor != null ? d.valor : d); },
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
  function acao(nome, arg) {
    if (gerais[nome]) gerais[nome](arg);
    else if (atual && atual.acoes[nome]) atual.acoes[nome](arg);
    if (atual) atual.desenhar();
  }

  // O que o placar de treino (cronometro_luta.js) usa daqui.
  var kit = {
    SOM: SOM, fmt: fmt, destravarAudio: destravarAudio, manterAcesa: manterAcesa,
    liberarTela: liberarTela, mudo: function () { return mudo; }
  };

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

  // Botões do placar de treino: data-luta="acao" (+ data-lado).
  document.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('[data-luta]');
    if (!b || b.disabled) return;
    var nome = b.getAttribute('data-luta');
    if (nome === 'nova' && !window.confirm('Começar uma nova luta? O placar volta a zero.')) return;
    acao(nome, b.getAttribute('data-lado'));
    b.blur();
  });

  // Teclado e controle remoto da TV (setas, OK, play/pause).
  document.addEventListener('keydown', function (ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    // Cardápio da TV aberto: as setas andam entre os cartões (cronometro_tv.js).
    var capa = document.getElementById('tvCapa');
    if (capa && !capa.hidden) return;
    var emControle = ev.target.closest && ev.target.closest('button, a, input, select');
    var k = ev.key;
    var nome = null;
    // Placar de treino: atalhos de pontuação (fora de campos de texto).
    var daLuta = atual && atual.tecla && !(ev.target.closest && ev.target.closest('input, select, textarea'))
      ? atual.tecla(k) : null;
    if (daLuta) {
      ev.preventDefault();
      if (emControle) ev.target.blur();
      acao(daLuta[0], daLuta[1]);
      return;
    }
    if (k === ' ' || k === 'Spacebar' || k === 'MediaPlayPause' || k === 'k' || k === 'K') nome = 'alternar';
    else if (k === 'Enter' && !emControle) nome = 'alternar';
    else if (k === 'ArrowRight' || k === 'MediaTrackNext') nome = 'pular';
    else if (k === 'ArrowLeft' || k === 'MediaTrackPrevious') nome = 'voltar';
    else if (k === 'ArrowUp') nome = 'mais30';
    else if (k === 'ArrowDown') nome = 'musica';
    else if (k === 'n' || k === 'N') nome = 'musica_proxima';
    else if (k === 'p' || k === 'P') nome = 'musica_anterior';
    else if (k === 'r' || k === 'R') nome = 'reiniciar';
    else if (k === 'm' || k === 'M') nome = 'som';
    else if (k === 'f' || k === 'F') nome = 'telacheia';
    else if (k === 'v' || k === 'V') nome = 'estilo';
    mostrarControles();
    if (!nome || (!atual && !gerais[nome])) return;
    ev.preventDefault();
    if (emControle) ev.target.blur();
    acao(nome);
  });

  window.Cronometro = {
    carregar: function (cfg) {
      if (atual) atual.parar();
      cfg = cfg || {};
      if (cfg.tema) aplicarTema(cfg.tema);
      var luta = cfg.modo === 'luta' && !!window.CronometroLuta;
      document.body.classList.toggle('modo-luta', luta);
      atual = luta ? window.CronometroLuta(cfg, kit) : criar(cfg);
      mostrarControles();
    },
    descarregar: function () {
      if (atual) atual.parar();
      atual = null;
      document.body.classList.remove('modo-luta');
      fase('is-pausado');
    },
    acao: acao,
    estado: function () {
      var e = atual ? atual.estado() : null;
      if (e && !e.musica) e.musica = musica.estado();
      return e;
    },
    somLiberado: function () { return !!audio && audio.state === 'running'; }
  };

  mostrarSom();
  if (window.CRONOMETRO) window.Cronometro.carregar(window.CRONOMETRO);
})();
