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
    // Enter in the field means OK (the form's first button, which Enter would
    // otherwise press, is Cancel)
    input.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); dlg.close('ok'); } };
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

// ─── Phone ────────────────────────────────────────────────────────────────────
// Menu button of the navbar. A click outside, on a link inside or Escape closes it.
function setNavOpen(open) {
  const nav = document.querySelector('.navbar');
  if (!nav) return;
  nav.classList.toggle('open', open);
  const btn = nav.querySelector('.nav-toggle');
  if (btn) btn.setAttribute('aria-expanded', open);
}
document.addEventListener('click', e => {
  const nav = document.querySelector('.navbar');
  setNavOpen(!!e.target.closest('.nav-toggle') && !!nav && !nav.classList.contains('open'));
});

// Tables with class stack-table become a list of blocks on a phone (style.css). For
// that every cell gets the head of its column (data-label) and its part in the
// block (data-m): title (first column without a part), value, actions, or none.
// A <th data-m="…"> sets the part; a column with an empty head is the buttons.
function labelStackTables(root) {
  (root || document).querySelectorAll('table.stack-table').forEach(table => {
    const heads = [...table.querySelectorAll('thead th')];
    const parts = heads.map(th => th.dataset.m || (th.textContent.trim() ? '' : 'actions'));
    if (!parts.includes('title')) parts[parts.findIndex(p => !p)] = 'title';
    table.querySelectorAll('tbody > tr').forEach(tr => {
      if (tr.querySelector(':scope > td[colspan]')) return;
      [...tr.children].forEach((td, i) => {
        const part = parts[i] || '', label = heads[i] ? heads[i].textContent.trim() : '';
        if (part) td.dataset.m = part;
        if (!part && label) td.dataset.label = label;
        const empty = !td.querySelector('input, select, button, a, img, svg') && ['', '–', '—'].includes(td.textContent.trim());
        if (empty && part !== 'value') td.dataset.empty = ''; else delete td.dataset.empty;
      });
    });
  });
}
document.addEventListener('DOMContentLoaded', () => labelStackTables());
document.addEventListener('htmx:afterSettle', () => labelStackTables());

// ─── Info symbol ──────────────────────────────────────────────────────────────
// .info-tip with a title: a click shows the title as a popover, because a phone has
// no hover. A click elsewhere, Escape or scrolling closes it.
function hideInfoPop() {
  const pop = document.getElementById('infoPop');
  if (pop) pop.hidden = true;
}
document.addEventListener('click', e => {
  const icon = e.target.closest('.info-tip[title]');
  let pop = document.getElementById('infoPop');
  const same = pop && !pop.hidden && pop._for === icon;
  hideInfoPop();
  if (icon) e.preventDefault();   // inside a <label>: no second click on its field, which would close this again
  if (!icon || same) return;
  if (!pop) {
    pop = document.createElement('div');
    pop.id = 'infoPop'; pop.className = 'info-pop';
    document.body.appendChild(pop);
  }
  pop.textContent = icon.title;
  pop._for = icon;
  pop.hidden = false;
  const r = icon.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
  pop.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px';
  pop.style.top = (r.bottom + h + 8 > innerHeight && r.top - h - 6 > 0 ? r.top - h - 6 : r.bottom + 6) + 'px';
});
window.addEventListener('scroll', hideInfoPop, {passive: true});
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  setNavOpen(false);
  hideInfoPop();
});
