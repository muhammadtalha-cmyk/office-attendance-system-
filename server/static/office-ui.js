/* Presentation preferences only. No fetch, API calls, timers, or data mutations. */
(() => {
  'use strict';
  const root = document.documentElement;
  const get = (key, fallback) => { try { return localStorage.getItem('motiongate.ui.' + key) || fallback; } catch (_) { return fallback; } };
  const save = (key, value) => { try { localStorage.setItem('motiongate.ui.' + key, value); } catch (_) { /* Private/storage-disabled browser: in-memory controls still work. */ } };
  root.dataset.mgTheme = get('theme', 'dark') === 'light' ? 'light' : 'dark';
  root.dataset.mgDensity = get('density', 'comfortable') === 'compact' ? 'compact' : 'comfortable';
  root.dataset.mgSidebar = get('sidebar', 'expanded') === 'collapsed' ? 'collapsed' : 'expanded';
  root.dataset.mgMobile = 'closed';
  document.addEventListener('DOMContentLoaded', () => {
    const mobile = window.matchMedia('(max-width: 900px)');
    const update = () => {
      document.querySelectorAll('[data-ui="theme"]').forEach(b => b.setAttribute('aria-pressed', String(root.dataset.mgTheme === 'dark')));
      document.querySelectorAll('[data-ui="density"]').forEach(b => b.setAttribute('aria-pressed', String(root.dataset.mgDensity === 'compact')));
      document.querySelectorAll('[data-ui="sidebar"]').forEach(b => b.setAttribute('aria-expanded', String(mobile.matches ? root.dataset.mgMobile === 'open' : root.dataset.mgSidebar !== 'collapsed')));
    };
    document.querySelectorAll('.side nav a').forEach(a => {
      const label = a.querySelector('.mg-nav-label');
      if (label) { a.title = label.textContent.trim(); a.setAttribute('aria-label', label.textContent.trim()); }
      if (a.classList.contains('on')) a.setAttribute('aria-current', 'page');
    });
    document.querySelectorAll('[data-ui]').forEach(button => button.addEventListener('click', () => {
      const action = button.dataset.ui;
      if (action === 'theme') { root.dataset.mgTheme = root.dataset.mgTheme === 'dark' ? 'light' : 'dark'; save('theme', root.dataset.mgTheme); }
      if (action === 'density') { root.dataset.mgDensity = root.dataset.mgDensity === 'compact' ? 'comfortable' : 'compact'; save('density', root.dataset.mgDensity); }
      if (action === 'sidebar') {
        if (mobile.matches) root.dataset.mgMobile = root.dataset.mgMobile === 'open' ? 'closed' : 'open';
        else { root.dataset.mgSidebar = root.dataset.mgSidebar === 'collapsed' ? 'expanded' : 'collapsed'; save('sidebar', root.dataset.mgSidebar); }
      }
      update();
    }));
    if (mobile.addEventListener) mobile.addEventListener('change', update);
    update();
  });
})();

if(window.self!==window.top){
 document.documentElement.classList.add('mg-embedded');
 try { const t=JSON.parse(localStorage.getItem('attendance_tweaks')||'{}').state;
 if(t?.theme)document.documentElement.dataset.mgTheme=t.theme; }catch(e){}
}
