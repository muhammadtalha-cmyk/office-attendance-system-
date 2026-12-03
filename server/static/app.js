// Lightbox: click any .avatar / gallery image to enlarge
document.addEventListener('click', e => {
  const lb = document.getElementById('lightbox');
  if (e.target.matches('img.avatar, .gallery img, img.snap')) { lb.querySelector('img').src = e.target.src; lb.classList.add('show'); }
  else if (lb.classList.contains('show')) lb.classList.remove('show');
});
// <form data-confirm="..."> asks before submitting
document.addEventListener('submit', e => {
  const m = e.target.getAttribute('data-confirm');
  if (m && !confirm(m)) e.preventDefault();
});

function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
function avatarNode(src, label) {
  if (src) { const i = el('img', 'avatar'); i.src = src; i.alt = label; return i; }
  return el('span', 'avatar none', (label || '?').charAt(0).toUpperCase());
}

// Live dashboard poll (dashboard + live pages)
let seenIds = null;
function startLive(statusOnly) {
  async function tick() {
    try {
      const r = await fetch('/api/live', { cache: 'no-store' });
      if (r.status === 401 || r.redirected) { location.reload(); return; }
      const d = await r.json();
      const pipe = document.getElementById('pipe');
      if (pipe) {
        pipe.className = 'badge ' + (d.pipeline.online ? 'ok' : 'bad');
        pipe.innerHTML = '<span class="dot ' + (d.pipeline.online ? 'on' : 'off') + '"></span>';
        pipe.append(d.pipeline.online ? 'cameras online (' + Object.keys(d.pipeline.cams).join(', ') + ')' : 'pipeline offline');
      }
      if (statusOnly) return;
      const set = (id, v) => { const n = document.getElementById(id); if (n) n.textContent = v; };
      set('k-enrolled', d.counts.enrolled); set('k-present', d.counts.attended); set('k-late', d.counts.late);
      set('k-absent', d.counts.absent); set('k-unknown', d.unknown);
      const feed = document.getElementById('feed'); if (!feed) return;
      const first = seenIds === null; const fresh = new Set();
      d.recent.forEach(a => { if (!first && !seenIds.has(a.id)) fresh.add(a.id); });
      seenIds = new Set(d.recent.map(a => a.id));
      feed.replaceChildren();
      if (!d.recent.length) { feed.append(el('div', 'empty', 'Waiting for the first arrival…')); return; }
      d.recent.forEach(a => {
        const it = el('div', 'item' + (fresh.has(a.id) ? ' fresh' : ''));
        const pair = el('div', 'pair'); pair.append(avatarNode(a.ref, a.name), el('span', 'arrow', '→'), avatarNode(a.snap, '?'));
        const meta = el('div', 'meta'); const nm = el('b'); const link = el('a', null, a.name); link.href = '/people/' + a.sid; nm.append(link);
        meta.append(nm, el('small', 'mut', a.roll + (a.dept ? ' · ' + a.dept : '') + ' · ' + a.time + (a.sim ? ' · match ' + Math.round(a.sim * 100) + '%' : '')));
        it.append(pair, meta, el('span', 'badge ' + a.status, a.status === 'late' ? 'Late' : 'Present'));
        feed.append(it);
      });
    } catch (err) { /* server restarting */ }
  }
  tick(); setInterval(tick, 3000);
}

// Enrolment: file picker previews + optional webcam capture
function initPhotoPicker() {
  const input = document.getElementById('photos'), prev = document.getElementById('previews');
  const vid = document.getElementById('camVideo'), start = document.getElementById('camStart'), snap = document.getElementById('camSnap');
  const files = new DataTransfer();
  function sync() {
    input.files = files.files; prev.replaceChildren();
    [...files.files].forEach((f, i) => { const im = el('img'); im.src = URL.createObjectURL(f); im.title = 'click to remove'; im.style.cursor = 'pointer';
      im.onclick = () => { const nd = new DataTransfer(); [...files.files].forEach((g, j) => { if (j !== i) nd.items.add(g); }); files.items.clear(); [...nd.files].forEach(g => files.items.add(g)); sync(); };
      prev.append(im); });
  }
  input.addEventListener('change', () => { [...input.files].forEach(f => files.items.add(f)); sync(); });
  start.onclick = async () => {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { alert('Webcam needs http://localhost or https. Use the file upload instead.'); return; }
    try { vid.srcObject = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' } }); vid.style.display = 'block'; snap.style.display = 'inline-flex'; start.style.display = 'none'; }
    catch (e) { alert('Could not open the webcam: ' + e.message); }
  };
  snap.onclick = () => {
    const c = document.createElement('canvas'); c.width = vid.videoWidth; c.height = vid.videoHeight; c.getContext('2d').drawImage(vid, 0, 0);
    c.toBlob(b => { files.items.add(new File([b], 'webcam_' + Date.now() + '.jpg', { type: 'image/jpeg' })); sync(); }, 'image/jpeg', 0.92);
  };
}
