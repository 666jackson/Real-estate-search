"use strict";

// 兩層照片交替。等授權資料就緒才顯示，下一張在切換前才解碼。
(async () => {
  const scene = document.getElementById('scenery');
  const [first, second] = scene.children;
  const toggle = document.getElementById('pause-bg');
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const places = ['臺北・晨曦', '信義・臺北一〇一', '圓山・大飯店', '貓空・纜車', '臺北・街景', '松山・八德路'];
  let credits;
  try {
    const response = await fetch('bg/credits.json');
    if (!response.ok) return;
    credits = await response.json();
    await first.decode();
  } catch {
    return;
  }

  let current = 0, active = first, paused = false, timer, revision = 0, step = 1;
  const canPlay = () => !motion.matches && !document.hidden && !paused;
  function show(index, image) {
    const item = credits[index];
    const licence = document.getElementById('licence');
    const source = document.getElementById('commons');
    document.getElementById('place').textContent = places[index];
    document.getElementById('author').textContent = item.author;
    licence.href = item.license_url;
    licence.textContent = item.license;
    source.href = item.source;
    source.title = item.title;
    document.getElementById('photo-credit').hidden = false;
    // 只改變上層透明度，兩張交疊期間不會透出底色。
    image.style.zIndex = '1';
    image.style.opacity = '1';
    if (image !== active) {
      active.style.zIndex = '0';
      active.style.opacity = '1';
    }
    current = index;
    active = image;
    step = 1;
  }

  function schedule() {
    clearTimeout(timer);
    const id = ++revision;
    toggle.hidden = motion.matches;
    if (!canPlay()) return;
    timer = setTimeout(async () => {
      const next = active === first ? second : first;
      const index = (current + step) % credits.length;
      next.style.transition = 'none';
      next.style.opacity = '0';
      next.src = 'bg/' + credits[index].file;
      try {
        await next.decode();
      } catch {
        if (id === revision) {
          step = step + 1 < credits.length ? step + 1 : 1;
          schedule();
        }
        return;
      }
      if (id !== revision || !canPlay()) return;
      next.style.transition = '';
      timer = setTimeout(() => {
        if (!canPlay()) return;
        show(index, next);
        schedule();
      }, 1500);
    }, 7500);
  }

  toggle.onclick = () => {
    paused = !paused;
    toggle.dataset.paused = String(paused);
    toggle.title = paused ? '繼續背景輪播' : '暫停背景輪播';
    toggle.setAttribute('aria-label', toggle.title);
    schedule();
  };
  document.addEventListener('visibilitychange', schedule);
  motion.addEventListener('change', schedule);
  first.style.transition = 'none';
  show(0, first);
  schedule();
})();
