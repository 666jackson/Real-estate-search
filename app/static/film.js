'use strict';

// One decoder, one local source at a time. The files already contain the speed-up.
const backgroundFilm = (() => {
  const video = document.getElementById('city-film');
  const play = document.getElementById('play');
  const credit = document.getElementById('author');
  const list = document.getElementById('video-credit');
  const expand = document.getElementById('film-details');
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const connection = navigator.connection;
  let clips = [], index = 0, failures = 0;
  let visible = true, paused = false, moving = false, resumeTimer;
  const allowed = () => !motion.matches && !connection?.saveData;

  function link(text, url) {
    const a = document.createElement('a');
    a.textContent = text;
    if (/^https:\/\//i.test(url)) {
      a.href = url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    }
    return a;
  }

  function showCredit(i) {
    const clip = clips[i];
    if (!clip) return;
    credit.textContent = '影像　' + clip.author;
    credit.title = clip.title + ' / ' + clip.license;
    for (const [n, row] of Array.from(list.children).entries()) {
      if (n === i) row.setAttribute('aria-current', 'true');
      else row.removeAttribute('aria-current');
    }
  }

  function updateButton() {
    play.hidden = !allowed() || !clips.length || failures >= clips.length;
    play.dataset.paused = String(paused);
    play.title = paused ? '播放背景影片' : '暫停背景影片';
    play.setAttribute('aria-label', play.title);
  }

  function sync() {
    if (!clips.length) return;
    updateButton();
    if (!allowed() || failures >= clips.length) {
      video.pause();
      if (video.hasAttribute('src')) {
        video.removeAttribute('src');
        video.load();
      }
      showCredit(0); // The poster is from the first clip.
      return;
    }
    if (paused || !visible || document.hidden || moving) {
      video.pause();
      return;
    }
    const src = 'video/' + clips[index].file;
    if (video.getAttribute('src') !== src) video.src = src;
    else if (!video.paused && !video.ended) return;
    video.play().catch(error => {
      if (error.name === 'NotAllowedError' && video.getAttribute('src') === src) {
        paused = true;
        updateButton();
      }
    });
  }

  video.muted = true;
  video.onloadeddata = () => {
    failures = 0;
    showCredit(index);
  };
  video.onended = () => {
    index = (index + 1) % clips.length;
    sync();
  };
  video.onerror = () => {
    if (!clips.length || !video.hasAttribute('src')) return;
    failures++;
    index = (index + 1) % clips.length;
    sync();
  };
  play.onclick = () => {
    paused = !paused;
    sync();
  };
  if (expand) expand.onclick = () => {
    list.hidden = !list.hidden;
    expand.setAttribute('aria-expanded', String(!list.hidden));
  };
  document.addEventListener('visibilitychange', sync);
  motion.addEventListener('change', sync);
  connection?.addEventListener('change', sync);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    sync();
  }).observe(video);

  fetch('video/credits.json').then(response => response.ok ? response.json() : []).then(data => {
    clips = data.filter(c => /^taipei-\d+\.mp4$/.test(c.file) && c.author && c.license);
    if (!clips.length) return;
    for (const clip of clips) {
      const row = document.createElement('li');
      const source = link(clip.author, clip.source);
      source.title = clip.title;
      source.setAttribute('aria-label', clip.author + ' / ' + clip.title);
      row.append(source, link(clip.license, clip.license_url));
      list.append(row);
    }
    showCredit(0);
    credit.parentElement.hidden = false;
    if (!expand) list.parentElement.hidden = false;
    sync();
  }).catch(() => { /* Keep the static poster when credits are unavailable. */ });

  // Yield to the map during pans, zooms and camera flights. Coalesce wheel bursts.
  function setMoving(value) {
    clearTimeout(resumeTimer);
    if (value) {
      moving = true;
      video.pause();
    } else if (moving) {
      resumeTimer = setTimeout(() => {
        moving = false;
        sync();
      }, 220);
    }
  }
  return {setMoving};
})();
