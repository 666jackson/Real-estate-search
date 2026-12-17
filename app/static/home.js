'use strict';
// Let the white links scroll with the film. Pin the solid bar over the light sections.
const header = document.querySelector('header');
new IntersectionObserver(([cover]) => {
  header.classList.toggle('solid', !cover.isIntersecting);
}, {rootMargin: '-80px 0px 0px'}).observe(document.querySelector('.opening'));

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
