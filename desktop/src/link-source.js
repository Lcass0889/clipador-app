'use strict';
// Link da live (modo "Link da live" do Gravar live): confere e normaliza o endereco colado pelo usuario.
//
// So aceita https e as plataformas em que o Clipador sabe tocar a live como um espectador: Twitch, YouTube e
// Kick. Nada e baixado: o player da plataforma toca numa janela oculta do programa e o gravador grava o que toca
// (recorder.js e player-preload.js). Usado pelo IPC (validacao) e pelo gravador (endereco do player e
// lista de enderecos para onde a janela do player pode navegar).

const { UserError } = require('./errors');

const MAX_URL = 2048;
// Primeiro trecho do caminho que nao e nome de canal
const TWITCH_RESERVED = new Set(['directory', 'videos', 'settings', 'search', 'downloads', 'p', 'jobs', 'turbo',
  'subscriptions', 'inventory', 'wallet', 'drops', 'friends', 'messages', 'moderator', 'u', 'popout', 'prime',
  'login', 'signup', 'store', 'broadcast', 'dashboard']);
const KICK_RESERVED = new Set(['categories', 'browse', 'following', 'search', 'video', 'videos', 'clips', 'category',
  'dashboard', 'settings', 'login', 'signup', 'terms-of-service', 'privacy-policy', 'community-guidelines']);

// Dominios (e subdominios) de cada plataforma: a janela do player nunca navega para fora deles.
const PLATFORM_HOSTS = Object.freeze({
  twitch: ['twitch.tv'],
  youtube: ['youtube.com'],
  kick: ['kick.com'],
});

const PLATFORM_NAMES = Object.freeze({ twitch: 'Twitch', youtube: 'YouTube', kick: 'Kick' });

const invalid = (message) => new UserError(message || 'Cole o link de uma live da Twitch, do YouTube ou da Kick.');

function hostIs(host, domain) {
  return host === domain || host.endsWith(`.${domain}`);
}

// A plataforma de um endereco (null se for de fora). Usado para conferir a navegacao da janela do player.
function platformOfHost(host) {
  const h = String(host || '').toLowerCase();
  if (hostIs(h, 'twitch.tv')) return 'twitch';
  if (hostIs(h, 'youtube.com') || h === 'youtu.be') return 'youtube';
  if (hostIs(h, 'kick.com')) return 'kick';
  return null;
}

// O endereco pertence a plataforma (dominio ou subdominio, sempre https)?
function isPlatformUrl(platform, value) {
  let url;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443')) return false;
  return (PLATFORM_HOSTS[platform] || []).some((domain) => hostIs(url.hostname.toLowerCase(), domain));
}

const segments = (url) => url.pathname.split('/').filter(Boolean).map((s) => decodeURIComponent(s));

function twitch(url, host) {
  let channel = '';
  if (host === 'player.twitch.tv') {
    if (url.searchParams.get('video') || url.searchParams.get('collection')) {
      throw invalid('Esse link é de um vídeo gravado. Use o link do canal ao vivo (twitch.tv/canal).');
    }
    channel = url.searchParams.get('channel') || '';
  } else if (host === 'twitch.tv' || host === 'www.twitch.tv' || host === 'm.twitch.tv') {
    const parts = segments(url);
    if (parts.length === 0) throw invalid('Falta o nome do canal no link (twitch.tv/canal).');
    if (TWITCH_RESERVED.has(parts[0].toLowerCase()) || parts.length > 1) {
      throw invalid('Use o link do canal ao vivo, no formato twitch.tv/canal.');
    }
    channel = parts[0];
  } else {
    throw invalid('Use o link do canal ao vivo, no formato twitch.tv/canal.');
  }
  channel = channel.toLowerCase();
  if (!/^[a-z0-9_]{2,25}$/.test(channel)) throw invalid('O nome do canal da Twitch no link não é válido.');
  return {
    platform: 'twitch',
    url: `https://www.twitch.tv/${channel}`,
    playerUrl: `https://player.twitch.tv/?channel=${channel}&parent=twitch.tv&muted=false&autoplay=true`,
    channel,
    videoId: null,
    label: `Twitch · ${channel}`,
    chatChannel: channel,
  };
}

function youtubeVideo(id) {
  if (!/^[\w-]{11}$/.test(id || '')) throw invalid('O código do vídeo do YouTube no link não é válido.');
  return {
    platform: 'youtube',
    url: `https://www.youtube.com/watch?v=${id}`,
    playerUrl: `https://www.youtube.com/watch?v=${id}`,
    channel: null,
    videoId: id,
    label: `YouTube · ${id}`,
    chatChannel: null,
  };
}

// A live que um canal estiver fazendo agora (youtube.com/@canal/live).
function youtubeChannel(kind, name) {
  const ok = kind === '@' ? /^[\w.-]{3,100}$/.test(name) : /^UC[\w-]{22}$/.test(name);
  if (!ok) throw invalid('O nome do canal do YouTube no link não é válido.');
  const pathName = kind === '@' ? `@${name}` : `channel/${name}`;
  const url = `https://www.youtube.com/${pathName}/live`;
  return {
    platform: 'youtube',
    url,
    playerUrl: url,
    channel: kind === '@' ? `@${name}` : name,
    videoId: null,
    label: `YouTube · ${kind === '@' ? `@${name}` : name}`,
    chatChannel: null,
  };
}

function youtube(url, host) {
  if (host === 'youtu.be') return youtubeVideo(segments(url)[0]);
  if (!['youtube.com', 'www.youtube.com', 'm.youtube.com'].includes(host)) {
    throw invalid('Use o link da live no YouTube (youtube.com/watch?v=… ou youtube.com/@canal/live).');
  }
  const parts = segments(url);
  if (parts[0] === 'watch') return youtubeVideo(url.searchParams.get('v'));
  if (['live', 'embed', 'v'].includes(parts[0]) && parts.length === 2) return youtubeVideo(parts[1]);
  if (parts[0] && parts[0].startsWith('@') && (parts.length === 1 || (parts.length === 2 && ['live', 'streams'].includes(parts[1])))) {
    return youtubeChannel('@', parts[0].slice(1));
  }
  if (parts[0] === 'channel' && parts[1] && (parts.length === 2 || (parts.length === 3 && ['live', 'streams'].includes(parts[2])))) {
    return youtubeChannel('UC', parts[1]);
  }
  if (parts[0] === 'shorts') throw invalid('Esse link é de um Short. Use o link da live.');
  throw invalid('Use o link da live no YouTube (youtube.com/watch?v=… ou youtube.com/@canal/live).');
}

function kick(url, host) {
  let parts = segments(url);
  if (host === 'player.kick.com') {
    if (parts.length !== 1) throw invalid('Use o link do canal ao vivo, no formato kick.com/canal.');
  } else if (host === 'kick.com' || host === 'www.kick.com') {
    if (parts.length === 0) throw invalid('Falta o nome do canal no link (kick.com/canal).');
    if (KICK_RESERVED.has(parts[0].toLowerCase()) || parts.length > 1) {
      throw invalid('Use o link do canal ao vivo, no formato kick.com/canal.');
    }
  } else {
    throw invalid('Use o link do canal ao vivo, no formato kick.com/canal.');
  }
  parts = parts.map((p) => p.toLowerCase());
  const channel = parts[0];
  if (!/^[a-z0-9_-]{2,30}$/.test(channel)) throw invalid('O nome do canal da Kick no link não é válido.');
  return {
    platform: 'kick',
    url: `https://kick.com/${channel}`,
    // o player embutido da Kick e mais leve que a pagina do canal (sem chat nem vitrine)
    playerUrl: `https://player.kick.com/${channel}`,
    channel,
    videoId: null,
    label: `Kick · ${channel}`,
    chatChannel: null,
  };
}

// value: o texto colado. Aceita sem "https://" (twitch.tv/canal). Devolve
// { platform, url, playerUrl, channel, videoId, label, chatChannel } ou lanca UserError com a explicacao.
function parseLiveUrl(value) {
  if (typeof value !== 'string') throw invalid();
  let text = value.trim();
  if (!text || text.length > MAX_URL) throw invalid();
  if (!/^[a-z][a-z0-9+.-]*:/i.test(text)) text = `https://${text}`;
  let url;
  try {
    url = new URL(text);
  } catch {
    throw invalid();
  }
  if (url.protocol !== 'https:') throw invalid('O link da live precisa começar com https://.');
  if (url.username || url.password || (url.port && url.port !== '443')) throw invalid();
  const host = url.hostname.toLowerCase();
  const platform = platformOfHost(host);
  let out;
  try {
    if (platform === 'twitch') out = twitch(url, host);
    else if (platform === 'youtube') out = youtube(url, host);
    else if (platform === 'kick') out = kick(url, host);
  } catch (err) {
    if (err && err.userFacing) throw err;
    throw invalid(); // decodeURIComponent de um caminho malformado, por exemplo
  }
  if (!out) throw invalid('O Clipador grava lives da Twitch, do YouTube e da Kick. Cole o link de uma delas.');
  return out;
}

module.exports = { parseLiveUrl, isPlatformUrl, platformOfHost, PLATFORM_HOSTS, PLATFORM_NAMES };
