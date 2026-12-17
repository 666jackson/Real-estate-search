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
