/* Placar de luta de TREINO — modo "luta" do cronômetro (templates/cronometro/tela.html).
 *
 * Nada a ver com o placar de competição (eventos_competicoes / judo_lutas):
 * aqui é o shiai do treino, sem chave nem gravação. Regras da IJF:
 *   - 2 waza-ari = ippon; ippon encerra a luta;
 *   - 3º shido = hansoku-make (vitória do adversário); hansoku-make direto também;
 *   - osaekomi: 10 s waza-ari, 20 s ippon; com o tempo esgotado a imobilização
 *     continua até o toketa;
 *   - fim do tempo: mais waza-ari vence; empate vai ao Golden Score (shido não
 *     decide), onde a primeira pontuação vence. Sem Golden Score, empate.
 *
 * window.CronometroLuta(cfg, kit) devolve a mesma interface do cronômetro de
 * rounds ({acoes, desenhar, estado, rodando, parar, tecla}); quem escolhe um
 * ou outro é window.Cronometro.carregar, então a TV comandada pelo celular
 * funciona igual.
 */
(function () {
  'use strict';

  var OSAE_WAZAARI = 10, OSAE_IPPON = 20;
  var LADOS = ['branco', 'azul'];
  var NOMES_LADO = { branco: 'Branco', azul: 'Azul' };

  function $(id) { return document.getElementById(id); }
  function outro(l) { return l === 'branco' ? 'azul' : 'branco'; }

  window.CronometroLuta = function (C, kit) {
    var SOM = kit.SOM, fmt = kit.fmt;
    var TEMPO_MS = (C.seg || 240) * 1000;
    var GOLDEN = C.golden !== false;

    function novoEstado() {
      return {
        lados: {
          branco: { nome: C.branco || 'Branco', w: 0, ippon: false, shido: 0, hm: false },
          azul: { nome: C.azul || 'Azul', w: 0, ippon: false, shido: 0, hm: false }
        },
        golden: false, esgotado: false, vencedor: null, motivo: ''
      };
    }
    var E = novoEstado();
    var rodando = false, fimEm = 0, restanteMs = TEMPO_MS, gsInicio = 0, gsAcumMs = 0;
    var osae = null;                 // {lado, inicio} — performance.now()
    var historico = [];              // fotos de E para o "desfazer"
    var ultimoSegOsae = -1;

    function agora() { return performance.now(); }
    function copia(o) { return JSON.parse(JSON.stringify(o)); }
    function guardar() { historico.push(copia(E)); if (historico.length > 60) historico.shift(); }
    function restante() { return rodando && !E.golden ? Math.max(0, fimEm - agora()) : restanteMs; }
    function gsDecorrido() { return rodando && E.golden ? gsAcumMs + (agora() - gsInicio) : gsAcumMs; }
    function osaeSeg() { return osae ? (agora() - osae.inicio) / 1000 : 0; }

    function pararRelogio() {
      if (!rodando) return;
      if (E.golden) gsAcumMs = gsDecorrido(); else restanteMs = restante();
      rodando = false;
    }

    // ---------------------------------------------------------- resultado
    function fim(lado, motivo) {
      pararRelogio();
      osae = null;
      E.vencedor = lado; E.motivo = motivo;
      kit.liberarTela();
      SOM.fim();
    }

    function marcarWazaari(lado, motivo) {
      var a = E.lados[lado];
      a.w += 1;
      if (a.w >= 2) fim(lado, 'Ippon (2 waza-ari)');
      else if (E.golden) fim(lado, motivo || 'Waza-ari no Golden Score');
      else SOM.contagem();
    }

    function avaliarFimDoTempo() {
      if (E.vencedor) return;
      var b = E.lados.branco.w, z = E.lados.azul.w;
      if (b !== z) { fim(b > z ? 'branco' : 'azul', 'Waza-ari'); return; }
      if (!GOLDEN) { E.vencedor = 'empate'; E.motivo = 'Empate'; kit.liberarTela(); SOM.fim(); return; }
      E.golden = true; gsAcumMs = 0;
      SOM.fim();
    }

    function resolverOsaekomi() {
      if (!osae) return;
      var s = osaeSeg(), lado = osae.lado;
      osae = null;
      ultimoSegOsae = -1;
      if (s >= OSAE_IPPON) { E.lados[lado].ippon = true; fim(lado, 'Ippon (osaekomi)'); }
      else if (s >= OSAE_WAZAARI) marcarWazaari(lado, 'Waza-ari (osaekomi) no Golden Score');
      if (E.esgotado && !E.vencedor) avaliarFimDoTempo();
    }

    // ---------------------------------------------------------- relógio
    function tique() {
      if (osae && !E.vencedor) {
        var s = osaeSeg();
        var inteiro = Math.floor(s);
        if (inteiro !== ultimoSegOsae) {
          ultimoSegOsae = inteiro;
          if (inteiro === OSAE_WAZAARI) SOM.descanso();
        }
        // 20 s, ou 10 s para quem já tem waza-ari (vira ippon), ou 10 s no
        // Golden Score (a primeira pontuação decide): encerra sem esperar o toketa.
        var a = E.lados[osae.lado];
        if (s >= OSAE_IPPON || (s >= OSAE_WAZAARI && (a.w >= 1 || E.golden))) {
          guardar();
          resolverOsaekomi();
        }
      }
      if (rodando && !E.golden && fimEm - agora() <= 0) {
        restanteMs = 0; rodando = false; E.esgotado = true;
        if (osae) SOM.contagem();        // osaekomi segue até o toketa
        else avaliarFimDoTempo();
      }
      desenhar();
    }

    // ---------------------------------------------------------- desenho
    function desenhar() {
      LADOS.forEach(function (l) {
        var a = E.lados[l];
        $('ltNome_' + l).textContent = a.nome;
        var pts = $('ltPontos_' + l);
        pts.textContent = a.ippon || a.w >= 2 ? 'IPPON' : String(a.w);
        pts.classList.toggle('is-ippon', a.ippon || a.w >= 2);
        $('ltRotuloPontos_' + l).textContent = a.ippon || a.w >= 2 ? '' : 'waza-ari';
        var sh = $('ltShidos_' + l);
        var html = '';
        for (var i = 0; i < Math.min(a.shido, 2); i++) html += '<i class="lt-cartao"></i>';
        if (a.hm) html += '<i class="lt-cartao lt-cartao--hm"></i>';
        sh.innerHTML = html;
        sh.setAttribute('aria-label', a.hm ? 'Hansoku-make' : a.shido + ' shido');
        $('ltLado_' + l).classList.toggle('is-vencedor', E.vencedor === l);
        $('ltLado_' + l).classList.toggle('is-osae', !!osae && osae.lado === l);
      });

      var rel = $('ltRelogio'), rot = $('ltRotulo');
      if (E.golden) {
        rel.textContent = fmt(Math.floor(gsDecorrido() / 1000));
        rot.textContent = 'Golden Score';
      } else {
        rel.textContent = fmt(Math.ceil(restante() / 1000));
        rot.textContent = E.esgotado ? 'Tempo esgotado' : '';
      }
      document.body.classList.toggle('lt-golden', E.golden);
      document.body.classList.toggle('lt-rodando', rodando);

      var o = $('ltOsae');
      if (osae) {
        var s = osaeSeg();
        o.hidden = false;
        o.className = 'lt-osae lt-osae--' + osae.lado;
        $('ltOsaeSeg').textContent = Math.floor(s);
        $('ltOsaeBarra').style.width = Math.min(100, s / OSAE_IPPON * 100).toFixed(1) + '%';
      } else {
        o.hidden = true;
      }

      var v = $('ltVencedor');
      if (E.vencedor) {
        v.hidden = false;
        v.textContent = E.vencedor === 'empate' ? 'Empate'
          : 'Vence ' + E.lados[E.vencedor].nome + ' · ' + E.motivo;
      } else {
        v.hidden = true;
      }

      var play = $('ltPlay');
      if (play) {
        play.textContent = rodando ? 'Matte' : 'Hajime';
        play.disabled = !!E.vencedor || (E.esgotado && !E.golden && !osae);
      }
      var tok = $('ltToketa');
      if (tok) tok.disabled = !osae;
    }

    // ---------------------------------------------------------- ações
    function podeMarcar() { return !E.vencedor; }
    var acoes = {
      alternar: function () {               // hajime / matte
        kit.destravarAudio();
        if (E.vencedor) return;
        if (osae && !rodando) { guardar(); resolverOsaekomi(); return; }   // tempo esgotado durante o osaekomi
        if (rodando) {
          if (osae) { guardar(); resolverOsaekomi(); }
          pararRelogio();
          kit.liberarTela();
          return;
        }
        if (E.esgotado && !E.golden) return;
        if (E.golden) gsInicio = agora(); else fimEm = agora() + restanteMs;
        rodando = true;
        kit.manterAcesa();
        SOM.trabalho();
      },
      wazaari: function (lado) {
        if (!podeMarcar() || !E.lados[lado]) return;
        guardar(); marcarWazaari(lado);
      },
      ippon: function (lado) {
        if (!podeMarcar() || !E.lados[lado]) return;
        guardar(); E.lados[lado].ippon = true; fim(lado, 'Ippon');
      },
      shido: function (lado) {
        if (!podeMarcar() || !E.lados[lado]) return;
        guardar();
        var a = E.lados[lado];
        a.shido += 1;
        if (a.shido >= 3) { a.hm = true; fim(outro(lado), 'Hansoku-make (3 shidos)'); }
        else SOM.contagem();
      },
      hansokumake: function (lado) {
        if (!podeMarcar() || !E.lados[lado]) return;
        guardar(); E.lados[lado].hm = true; fim(outro(lado), 'Hansoku-make');
      },
      osaekomi: function (lado) {
        if (!podeMarcar() || !E.lados[lado]) return;
        kit.destravarAudio();
        if (osae) { osae.lado = lado; return; }   // troca de quem segura, o tempo continua
        if (!rodando) return;                       // só com o hajime dado
        osae = { lado: lado, inicio: agora() };
        ultimoSegOsae = -1;
        SOM.preparacao();
      },
      toketa: function () {
        if (!osae) return;
        guardar(); resolverOsaekomi();
      },
      desfazer: function () {
        var antes = historico.pop();
        if (!antes) return;
        var estavaEncerrada = !!E.vencedor;
        E = antes;
        osae = null;
        // Desfazer a marcação que encerrou a luta volta para o tempo parado.
        if (estavaEncerrada && !E.vencedor) rodando = false;
      },
      nova: function () {
        rodando = false; osae = null; historico = [];
        E = novoEstado(); restanteMs = TEMPO_MS; gsAcumMs = 0;
        kit.liberarTela();
      },
      // Botões do cronômetro de rounds que não fazem sentido na luta.
      pular: function () {}, voltar: function () {}, mais30: function () {}, reiniciar: function () {}
    };

    // Atalhos de teclado (notebook na mesa): 1-4 branco, 7-0 azul.
    var TECLAS = {
      '1': ['wazaari', 'branco'], '2': ['ippon', 'branco'], '3': ['shido', 'branco'], '4': ['osaekomi', 'branco'],
      '7': ['wazaari', 'azul'], '8': ['ippon', 'azul'], '9': ['shido', 'azul'], '0': ['osaekomi', 'azul'],
      't': ['toketa'], 'T': ['toketa'], 'u': ['desfazer'], 'U': ['desfazer'], 'Backspace': ['desfazer'],
      'n': ['nova'], 'N': ['nova']
    };

    function estado() {
      return {
        luta: true, modelo: C.nome || 'Luta', rodando: rodando, golden: E.golden, esgotado: E.esgotado,
        tempo: $('ltRelogio').textContent, vencedor: E.vencedor, motivo: E.motivo,
        osaekomi: osae ? { lado: osae.lado, seg: Math.floor(osaeSeg()), ms: Math.round(osaeSeg() * 1000) } : null,
        relogio: E.golden ? { ms: Math.round(gsDecorrido()), sentido: 1 } : { ms: Math.round(restante()), sentido: -1 },
        branco: copia(E.lados.branco), azul: copia(E.lados.azul), mudo: kit.mudo()
      };
    }

    var relogio = setInterval(tique, 100);
    desenhar();
    return {
      luta: true, acoes: acoes, desenhar: desenhar, estado: estado,
      rodando: function () { return rodando; },
      tecla: function (k) { return TECLAS[k] || null; },
      parar: function () { clearInterval(relogio); rodando = false; osae = null; kit.liberarTela(); }
    };
  };

  window.CronometroLuta.LADOS = LADOS;
  window.CronometroLuta.NOMES_LADO = NOMES_LADO;
})();
