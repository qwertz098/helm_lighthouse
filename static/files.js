// Files: two panes side by side (templates/docs/_pane.html). Each pane keeps its
// state in data-side / data-root / data-path; everything here works from that.
(function () {
  const fm = document.getElementById('fm');
  if (!fm) return;

  const paneOf = el => el.closest('.fm-pane');
  const other = pane => document.getElementById(pane.dataset.side === 'L' ? 'pane-R' : 'pane-L');
  const selected = pane => [...pane.querySelectorAll('.fm-check:checked')].map(c => c.value);

  function url(pane) {
    return `/files/pane?side=${pane.side}&root=${encodeURIComponent(pane.root)}&path=${encodeURIComponent(pane.path)}`;
  }

  function remember() {
    const l = document.getElementById('pane-L'), r = document.getElementById('pane-R');
    const q = new URLSearchParams();
    if (l && l.dataset.path) q.set('l', l.dataset.path);
    if (r && r.dataset.root) q.set('rr', r.dataset.root);
    if (r && r.dataset.path && r.dataset.path !== r.dataset.root) q.set('r', r.dataset.path);
    history.replaceState(null, '', '/files' + (q.toString() ? '?' + q : ''));
  }

  function load(side, root, path) {
    return htmx.ajax('GET', url({side, root, path}), {target: '#pane-' + side, swap: 'outerHTML'}).then(remember);
  }

  function reloadAll() {
    return Promise.all([...fm.querySelectorAll('.fm-pane')].map(p => load(p.dataset.side, p.dataset.root, p.dataset.path)));
  }

  async function post(path, body) {
    const r = await fetch(path, {method: 'POST', body, credentials: 'same-origin'});
    if (!r.ok) {
      let msg = '';
      try { msg = (await r.json()).detail || ''; } catch (_) { msg = ''; }
      showToast(msg || `Failed (${r.status})`, 'error');
      return false;
    }
    return true;
  }

  function form(pane, prefix = '') {
    const f = new FormData();
    f.append(prefix + 'side', pane.dataset.side);
    f.append(prefix + 'root', pane.dataset.root);
    f.append(prefix + 'path', pane.dataset.path);
    return f;
  }

  function updateSelection(pane) {
    const n = selected(pane).length;
    const bar = pane.querySelector('.fm-sel');
    if (!bar) return;
    bar.hidden = n === 0;
    bar.querySelector('.fm-count').textContent = `${n} selected`;
    const all = pane.querySelector('.fm-check-all');
    const boxes = pane.querySelectorAll('.fm-check');
    if (all) {
      all.checked = n > 0 && n === boxes.length;
      all.indeterminate = n > 0 && n < boxes.length;
    }
  }

  async function act(pane, what) {
    const items = selected(pane);
    if (what === 'mkdir') {
      const name = await promptDialog({text: 'New folder', placeholder: 'Folder name', ok: 'Create'});
      if (!name) return;
      const f = form(pane);
      f.append('name', name.trim());
      if (await post('/files/mkdir', f)) reloadAll();
      return;
    }
    if (!items.length) return;
    if (what === 'zip') {
      const q = new URLSearchParams({side: pane.dataset.side, root: pane.dataset.root});
      items.forEach(i => q.append('item', i));
      window.location.href = '/files/zip?' + q;
      return;
    }
    if (what === 'delete') {
      const ok = await confirmDialog({
        text: `Delete ${items.length === 1 ? `'${items[0].split('/').pop()}'` : items.length + ' items'}?`,
        more: 'Folders are deleted with everything in them. Deleted files are moved to docs-deleted next to the data, from where they can be restored by hand.',
      });
      if (!ok) return;
      const f = form(pane);
      items.forEach(i => f.append('item', i));
      if (await post('/files/delete', f)) reloadAll();
      return;
    }
    if (what === 'copy' || what === 'move') {
      const target = other(pane);
      if (!target || !target.dataset.side) return;
      const where = target.querySelector('.fm-crumbs span:last-child');
      if (what === 'move') {
        const ok = await confirmDialog({
          text: `Move ${items.length === 1 ? `'${items[0].split('/').pop()}'` : items.length + ' items'} to '${where ? where.textContent : 'the other side'}'?`,
          more: 'They are removed here. A name that is taken there gets " (2)"; nothing is overwritten.',
          ok: 'Move', danger: false,
        });
        if (!ok) return;
      }
      const f = new FormData();
      for (const [k, v] of form(pane, 'src_')) f.append(k, v);
      for (const [k, v] of form(target, 'dst_')) f.append(k, v);
      f.append('mode', what);
      items.forEach(i => f.append('item', i));
      if (await post('/files/transfer', f)) {
        showToast(`${what === 'move' ? 'Moved' : 'Copied'}: ${items.length}`);
        reloadAll();
      }
    }
  }

  async function upload(pane, input, zip) {
    if (!input.files.length) return;
    const f = form(pane);
    for (const file of input.files) f.append('file', file);
    showToast(zip ? 'Extracting …' : `Uploading ${input.files.length} file(s) …`);
    if (await post(zip ? '/files/upload-zip' : '/files/upload', f)) {
      showToast(zip ? 'Extracted' : 'Uploaded');
      reloadAll();
    }
    input.value = '';
  }

  function toggle(btn) {
    const node = btn.closest('.tn');
    const pane = paneOf(btn);
    const open = !node.classList.contains('tn-open');
    node.classList.toggle('tn-open', open);
    if (open && !btn.dataset.loaded) {
      btn.dataset.loaded = '1';
      const q = `/files/tree?side=${pane.dataset.side}&root=${encodeURIComponent(pane.dataset.root)}&path=${encodeURIComponent(node.dataset.path)}`;
      htmx.ajax('GET', q, {target: node.querySelector(':scope > .tn-children'), swap: 'innerHTML'});
    }
  }

  fm.addEventListener('click', e => {
    const open = e.target.closest('[data-open]');
    if (open) {
      e.preventDefault();
      const pane = paneOf(open);
      load(pane.dataset.side, pane.dataset.root, open.dataset.open);
      return;
    }
    const t = e.target.closest('.tn-toggle:not(.tn-leaf)');
    if (t) { toggle(t); return; }
    const a = e.target.closest('[data-act]');
    if (a) act(paneOf(a), a.dataset.act);
  });

  fm.addEventListener('change', e => {
    const pane = paneOf(e.target);
    if (!pane) return;
    if (e.target.matches('.fm-check-all')) {
      pane.querySelectorAll('.fm-check').forEach(c => { c.checked = e.target.checked; });
      updateSelection(pane);
    } else if (e.target.matches('.fm-check')) {
      updateSelection(pane);
    } else if (e.target.matches('.fm-upload')) {
      upload(pane, e.target, false);
    } else if (e.target.matches('.fm-unzip')) {
      upload(pane, e.target, true);
    } else if (e.target.matches('select.fm-helm')) {
      load('R', e.target.value, e.target.value);
    }
  });

  // many Helms: a search field with suggestions; a name picked from them opens it
  function pickHelm(input) {
    const opt = [...document.querySelectorAll('#fm-helm-list option')].find(o => o.value === input.value);
    if (opt) load('R', opt.dataset.folder, opt.dataset.folder);
  }
  fm.addEventListener('input', e => { if (e.target.matches('.fm-helm-search')) pickHelm(e.target); });
  fm.addEventListener('focusin', e => { if (e.target.matches('.fm-helm-search')) e.target.select(); });
  fm.addEventListener('keydown', e => {
    if (!e.target.matches('.fm-helm-search') || e.key !== 'Enter') return;
    e.preventDefault();
    const q = e.target.value.trim().toLowerCase();
    const hits = [...document.querySelectorAll('#fm-helm-list option')].filter(o => o.value.toLowerCase().includes(q));
    if (hits.length) { e.target.value = hits[0].value; pickHelm(e.target); }
  });

  // drop files from the computer onto a pane: upload into the folder it shows
  fm.addEventListener('dragover', e => {
    const pane = paneOf(e.target);
    if (pane && e.dataTransfer && [...e.dataTransfer.types].includes('Files')) {
      e.preventDefault();
      pane.classList.add('fm-drop');
    }
  });
  fm.addEventListener('dragleave', e => {
    const pane = paneOf(e.target);
    if (pane && !pane.contains(e.relatedTarget)) pane.classList.remove('fm-drop');
  });
  fm.addEventListener('drop', e => {
    const pane = paneOf(e.target);
    if (!pane || !e.dataTransfer || !e.dataTransfer.files.length) return;
    e.preventDefault();
    pane.classList.remove('fm-drop');
    upload(pane, {files: e.dataTransfer.files, set value(_) {}}, false);
  });

  remember();
})();
