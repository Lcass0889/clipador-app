'use strict';
// Padrao de teste (ver ../test-pattern.js). O segundo s (desde que a pagina abriu) aparece como dois cinzas:
// faixa 1 = unidade, faixa 2 = dezena, cada uma com o nivel 12 + 25 x digito (0..9). O resto da tela tem o
// contador de quadros, o relogio e uma barra que anda a cada quadro (a imagem nunca fica parada sozinha).

(() => {
  const canvas = document.getElementById('c');
  const ctx = canvas.getContext('2d');
  const t0 = performance.now();
  let frame = 0;
  let frozen = false;
  let black = false;
  let silent = false;

  const level = (digit) => 12 + 25 * digit;

  function fit() {
    canvas.width = Math.max(2, window.innerWidth);
    canvas.height = Math.max(2, window.innerHeight);
  }
  window.addEventListener('resize', fit);
  fit();

  function draw() {
    requestAnimationFrame(draw);
    if (frozen) return;
    const w = canvas.width;
    const h = canvas.height;
    if (black) {
      ctx.fillStyle = '#000';
      ctx.fillRect(0, 0, w, h);
      return;
    }
    frame += 1;
    const elapsed = (performance.now() - t0) / 1000;
    const sec = Math.floor(elapsed);
    const units = level(sec % 10);
    const tens = level(Math.floor(sec / 10) % 10);
    ctx.fillStyle = '#203040';
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = `rgb(${units},${units},${units})`;
    ctx.fillRect(0, 0, Math.round(w / 4), h);
    ctx.fillStyle = `rgb(${tens},${tens},${tens})`;
    ctx.fillRect(Math.round(w / 4), 0, Math.round(w / 4), h);
    ctx.fillStyle = '#ffffff';
    ctx.font = `bold ${Math.round(h / 7)}px Consolas, monospace`;
    ctx.fillText(`#${frame}`, Math.round(w / 2) + 16, Math.round(h / 3));
    const mm = String(Math.floor(elapsed / 60)).padStart(2, '0');
    const ss = (elapsed % 60).toFixed(2).padStart(5, '0');
    ctx.fillText(`${mm}:${ss}`, Math.round(w / 2) + 16, Math.round((h * 2) / 3));
    ctx.fillStyle = '#ffcc00';
    ctx.fillRect((frame * 8) % w, h - 18, 24, 18);
  }
  requestAnimationFrame(draw);

  // Som: tom continuo de 19 kHz e ruido de 0,5 s no segundo 5 de cada dezena, so acima de 18 kHz.
  // Agudo demais para o ouvido (o teste roda com o som do PC ligado e a pessoa usando o computador), mas o
  // gravador pega pelo som do computador e o medidor (RMS) mede igual: ~-23 dBFS, longe do limite de -40.
  // Entra e sai em rampa: comecar ou cortar um tom de uma vez faz um estalo que se ouve.
  const LEVEL = 0.1;
  let audio = null;
  try {
    const ac = new AudioContext();
    const tone = Math.min(19000, ac.sampleRate / 2 - 1500);
    const osc = ac.createOscillator();
    osc.frequency.value = tone;
    const gain = ac.createGain();
    gain.gain.setValueAtTime(0, ac.currentTime);
    gain.gain.setTargetAtTime(LEVEL, ac.currentTime + 0.05, 0.15);
    osc.connect(gain).connect(ac.destination);
    osc.start();
    // ruido passado por dois passa-altas: sobra so o chiado acima do que se ouve
    const hp1 = ac.createBiquadFilter();
    hp1.type = 'highpass';
    hp1.frequency.value = tone - 1000;
    const hp2 = ac.createBiquadFilter();
    hp2.type = 'highpass';
    hp2.frequency.value = tone - 1000;
    const noiseGain = ac.createGain();
    noiseGain.gain.value = 0.6;
    hp1.connect(hp2).connect(noiseGain).connect(ac.destination);
    const noise = ac.createBuffer(1, Math.round(ac.sampleRate * 0.5), ac.sampleRate);
    const data = noise.getChannelData(0);
    const fade = Math.round(ac.sampleRate * 0.05);
    for (let i = 0; i < data.length; i += 1) {
      const edge = Math.min(1, i / fade, (data.length - 1 - i) / fade);
      data[i] = (Math.random() * 2 - 1) * 0.5 * edge;
    }
    let lastBurst = -1;
    setInterval(() => {
      const sec = Math.floor((performance.now() - t0) / 1000);
      if (silent || sec % 10 !== 5 || sec === lastBurst) return;
      lastBurst = sec;
      const src = ac.createBufferSource();
      src.buffer = noise;
      src.connect(hp1);
      src.start();
    }, 100);
    if (ac.state === 'suspended') ac.resume().catch(() => {});
    audio = { ac, gain, tone };
  } catch { /* sem som: o teste de silencio acusa */ }

  window.pattern = {
    setSilent(value) {
      silent = !!value;
      if (audio) audio.gain.gain.setTargetAtTime(silent ? 0 : LEVEL, audio.ac.currentTime, 0.05);
      return true;
    },
    freeze(value) {
      frozen = !!value;
      return true;
    },
    black(value) {
      black = !!value;
      return true;
    },
    info() {
      return { frame, elapsed: (performance.now() - t0) / 1000, audio: audio ? audio.ac.state : 'none', frozen, black, silent };
    },
  };
})();
