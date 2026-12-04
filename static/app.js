// Dialogs and messages of the app, same behaviour as in OPC2Influx (static/js/app.js).
// The browser's own confirm() / prompt() / alert() are silently suppressed in some
// places (e.g. when Helm runs inside the IXON portal's frame), so nothing here uses them.

// ─── Confirmation dialog ──────────────────────────────────────────────────────
// confirmDialog('Delete x?') or confirmDialog({text, more, ok, danger}) → Promise<boolean>.
// The first paragraph is the question; text after a blank line is the explanation.
// Deleting / removing / revoking is "danger": red button named after the action,
// and Cancel has the focus.
const CONFIRM_DANGER = /^(delete|remove|stop|revoke|discard|clear|overwrite|this will overwrite)\b/i;
function confirmDialog(options) {
  const o = typeof options === 'string' ? {text: options} : {...options};
  const dlg = document.getElementById('confirmDlg');
  if (!dlg || !dlg.showModal) return Promise.resolve(window.confirm(o.text));
  const [text, ...rest] = String(o.text || '').split(/\n\s*\n/);
  const more = o.more !== undefined ? o.more : rest.join('\n\n');
  const danger = o.danger !== undefined ? o.danger : CONFIRM_DANGER.test(text);
  const verb = (text.match(/^[A-Za-z]+/) || ['OK'])[0];
  const okBtn = document.getElementById('confirmDlgOk');
  document.getElementById('confirmDlgText').textContent = text;
  document.getElementById('confirmDlgMore').textContent = more;
  okBtn.textContent = o.ok || (danger && !/^this$/i.test(verb) ? verb : 'OK');
  okBtn.className = 'btn btn-sm ' + (danger ? 'btn-danger' : 'btn-primary');
  return new Promise(resolve => {
    dlg.returnValue = 'cancel';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), {once: true});
    dlg.showModal();
    (danger ? document.getElementById('confirmDlgCancel') : okBtn).focus();
  });
}
window.confirmDialog = confirmDialog;

// hx-confirm="…" on any element: ask in the app's dialog, then send the request
document.addEventListener('htmx:confirm', e => {
  if (!e.detail.question) return;
  e.preventDefault();
  confirmDialog(e.detail.question).then(yes => { if (yes) e.detail.issueRequest(true); });
});

// <form data-confirm="…"> or a submit button with data-confirm: ask, then submit.
document.addEventListener('submit', e => {
  const form = e.target, btn = e.submitter;
  const text = (btn && btn.dataset.confirm) || form.dataset.confirm;
  if (!text || form._confirmed) { form._confirmed = false; return; }
  e.preventDefault();
  e.stopPropagation();
  confirmDialog(text).then(yes => {
    if (!yes) return;
    form._confirmed = true;
    if (form.requestSubmit) form.requestSubmit(btn || undefined); else form.submit();
  });
}, true);

// ─── Input dialog ─────────────────────────────────────────────────────────────
// promptDialog({text, value, placeholder, ok}) → Promise<string|null> (null = cancelled).
function promptDialog(options) {
  const o = typeof options === 'string' ? {text: options} : {...options};
  const dlg = document.getElementById('promptDlg');
  if (!dlg || !dlg.showModal) return Promise.resolve(window.prompt(o.text, o.value || ''));
  const input = document.getElementById('promptDlgInput');
  document.getElementById('promptDlgText').textContent = o.text || '';
  document.getElementById('promptDlgOk').textContent = o.ok || 'OK';
  input.value = o.value || '';
  input.placeholder = o.placeholder || '';
  return new Promise(resolve => {
    dlg.returnValue = 'cancel';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok' ? input.value : null), {once: true});
    dlg.showModal();
    input.focus();
    input.select();
  });
}
window.promptDialog = promptDialog;

// ─── Toast ────────────────────────────────────────────────────────────────────
// showToast('Saved') / showToast('Could not save', 'error'). Errors stay longer.
let _toastTimer = null;
function showToast(msg, type) {
  const toast = document.getElementById('toast');
  if (!toast) return;
  toast.textContent = msg;
  toast.className = 'toast toast-' + (type || 'info') + ' show';
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => { toast.className = 'toast'; }, type === 'error' ? 6000 : 3000);
}
window.showToast = showToast;

// A request that fails (server down, 4xx/5xx) must not just do nothing
document.addEventListener('htmx:responseError', e => {
  const xhr = e.detail.xhr;
  let msg = '';
  try { msg = JSON.parse(xhr.responseText).detail || ''; } catch (_) { /* not JSON */ }
  showToast(msg && typeof msg === 'string' ? msg : `Request failed (${xhr.status})`, 'error');
});
document.addEventListener('htmx:sendError', () => showToast('Server not reachable', 'error'));

// ─── Navigation on small screens ──────────────────────────────────────────────
document.addEventListener('click', e => {
  const nav = document.querySelector('.navbar');
  if (!nav) return;
  if (e.target.closest('.navbar-toggle')) {
    const open = nav.classList.toggle('nav-open');
    e.target.closest('.navbar-toggle').setAttribute('aria-expanded', open);
  } else if (!e.target.closest('.navbar-links')) {
    nav.classList.remove('nav-open');
  }
});
