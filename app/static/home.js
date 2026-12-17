'use strict';
const form = document.querySelector('#search');
const field = form.elements.q;
form.onsubmit = event => {
  event.preventDefault();
  const query = field.value.trim();
  if (query) location.assign('/map?q=' + encodeURIComponent(query));
  else field.focus();
};
field.onkeydown = event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    form.requestSubmit();
  }
};
document.querySelectorAll('.examples button').forEach(button => {
  button.onclick = () => {
    field.value = button.textContent;
    field.focus();
    field.setSelectionRange(field.value.length, field.value.length);
  };
});
fetch('/api/chat/status', {signal: AbortSignal.timeout(6000)})
  .then(response => response.ok ? response.json() : null)
  .catch(() => null)
  .then(status => { document.querySelector('.offline').hidden = status?.available === true; });

const film = document.querySelector('#city-film');
const toggle = document.querySelector('#play');
// A missing poster and a failed video must leave the painted horizon visible.
const poster = new Image();
poster.onload = () => film.classList.add('has-poster');
poster.src = film.poster;
film.onloadeddata = () => film.classList.add('has-video');
film.onemptied = () => film.classList.remove('has-video');
const motion = matchMedia('(prefers-reduced-motion: reduce)');
const connection = navigator.connection;
const videoAllowed = () => !motion.matches && !connection?.saveData;
let pausedByUser = false, visible = true;
// Six licensed clips (video/credits.json) play in turn, already encoded at 1.5x speed.
let clips = [], clip = 0;
const creditsReady = fetch('video/credits.json').then(r => r.ok ? r.json() : []).catch(() => [])
  .then(data => { clips = (Array.isArray(data) ? data : [data]).filter(c => c?.file); return clips; });
function loadClip(i) {
  if (!clips.length) return;
  clip = (i + clips.length) % clips.length;
  film.src = 'video/' + clips[clip].file;
  showCredit(clips[clip]);
}
film.onended = () => { loadClip(clip + 1); syncPlayback(); };
function syncPlayback() {
  if (!videoAllowed()) {
    film.pause();
    if (film.getAttribute('src')) {
      film.removeAttribute('src');
      film.load();
    }
    toggle.hidden = true;
    return;
  }
  if (!film.getAttribute('src')) loadClip(clip);
  if (pausedByUser || document.hidden || !visible) {
    film.autoplay = false;
    film.pause();
  }
  else {
    film.autoplay = true;
    film.play().catch(error => {
      if (error.name === 'NotAllowedError' && videoAllowed()) film.onpause();
    });
  }
}
film.onplaying = film.onpause = film.oncanplay = () => {
  toggle.hidden = !videoAllowed() || film.readyState < 2;
  toggle.textContent = film.paused ? '播放' : '暫停';
  toggle.setAttribute('aria-label', toggle.textContent + '背景影片');
};
toggle.onclick = () => {
  pausedByUser = !film.paused;
  syncPlayback();
};
motion.addEventListener('change', syncPlayback);
connection?.addEventListener('change', syncPlayback);
document.addEventListener('visibilitychange', syncPlayback);
new IntersectionObserver(([entry]) => {
  visible = entry.isIntersecting;
  syncPlayback();
}).observe(film);
creditsReady.then(syncPlayback);

function creditLink(text, url) {
  const link = document.createElement('a');
  link.textContent = text;
  if (/^https?:\/\//i.test(url)) link.href = url;
  return link;
}
function showCredit(c) {
  const author = document.querySelector('#author');
  author.textContent = `影像 ${c.author} · ${c.site || c.license}`;
  author.hidden = false;
}
creditsReady.then(list => {
  if (!list.length) return;
  const line = document.querySelector('#video-credit');
  list.forEach((c, i) => {
    if (i) line.append('、');
    line.append(creditLink(c.author, c.source), ' ／ ', creditLink(c.license, c.license_url));
  });
  line.hidden = false;
});
