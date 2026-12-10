(() => {
  // Any same-origin API call that finds the session expired sends the user back to sign in.
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async (...args) => {
    const response = await nativeFetch(...args);
    if (response.status === 401 && !location.pathname.startsWith('/login')) {
      location.href = `/login.html?next=${encodeURIComponent(location.pathname + location.search)}`;
    }
    return response;
  };

  const path = location.pathname === '/dashboard.html' ? '/' : location.pathname;
  const inhousePage = new URLSearchParams(location.search).get('page') || 'overview';
  const activeKey = path === '/inhouse/comparison.html' ? path : path.startsWith('/inhouse/') ? `/inhouse/?page=${inhousePage}` : path;
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const rainfallLinks = [
    ['/', 'Rainfall overview'],
    ['/weekly-seasonality.html', 'Rainfall seasonality'],
    ['/cumulative-rainfall.html', 'Cumulative rainfall'],
    ['/two-week-comparison.html', 'Historical comparison'],
    ['/last-week-accuracy.html', 'Last week accuracy'],
    ['/forecast-changes.html', 'Forecast changes'],
  ];
  const inhouseLinks = [
    ['/inhouse/?page=overview', 'Rainfall overview'],
    ['/inhouse/?page=seasonality', 'Plantation Rainfall Seasonality'],
    ['/inhouse/comparison.html', 'SAP vs Open-Meteo'],
    ['/inhouse/?page=cumulative', 'Cumulative rainfall'],
  ];
  const adminLinks = [['/admin/users.html', 'User management']];

  const isActive = href => activeKey === href;
  const linksHtml = links => links.map(([href, label]) =>
    `<a href="${href}"${isActive(href) ? ' class="active" aria-current="page"' : ''}>${label}</a>`
  ).join('');

  const sidebar = document.createElement('aside');
  sidebar.className = 'site-sidebar';
  sidebar.setAttribute('aria-label', 'Weather dashboard navigation');
  sidebar.innerHTML = '<a class="sidebar-brand" href="/"><small>All Regions</small><strong>Regional Rainfall</strong></a>';
  document.body.prepend(sidebar);
  document.body.classList.add('with-sidebar');

  function render(me) {
    const can = section => me.sections.includes(section);
    const isInhouse = path.startsWith('/inhouse/');
    const isAdmin = path.startsWith('/admin/');
    const inhouseOpen = isInhouse;
    const integrated = can('all_regions') && can('inhouse');
    const inhouseOverview = integrated && isInhouse && inhousePage === 'overview' &&
      path !== '/inhouse/comparison.html';
    const sections = [];
    if (can('inhouse') && !integrated) sections.push(`
      <section class="sidebar-section">
        <button class="sidebar-toggle sidebar-section-toggle" type="button" aria-expanded="${inhouseOpen}" aria-controls="inhouseMenu">
          <span>Inhouse Plantation</span><i aria-hidden="true"></i>
        </button>
        <nav id="inhouseMenu" class="sidebar-links sidebar-section-links"${inhouseOpen ? '' : ' hidden'}>${linksHtml(inhouseLinks)}</nav>
      </section>`);
    if (can('all_regions')) {
      const open = inhouseOverview || (!isInhouse && !isAdmin && path !== '/account/password.html');
      const links = inhouseOverview
        ? [['/inhouse/?page=overview', 'Rainfall overview'], ...rainfallLinks.slice(1)]
        : rainfallLinks;
      sections.push(`
        <section class="sidebar-section">
          <button class="sidebar-toggle sidebar-section-toggle" type="button" aria-expanded="${open}" aria-controls="rainfallMenu">
            <span>Rainfall</span><i aria-hidden="true"></i>
          </button>
          <nav id="rainfallMenu" class="sidebar-links"${open ? '' : ' hidden'}>${linksHtml(links)}</nav>
        </section>`);
    }
    if (can('user_admin')) sections.push(`
      <section class="sidebar-section">
        <button class="sidebar-toggle sidebar-section-toggle" type="button" aria-expanded="${isAdmin}" aria-controls="adminMenu">
          <span>Administration</span><i aria-hidden="true"></i>
        </button>
        <nav id="adminMenu" class="sidebar-links sidebar-section-links"${isAdmin ? '' : ' hidden'}>${linksHtml(adminLinks)}</nav>
      </section>`);

    for (const item of document.querySelectorAll('[data-requires-section]')) {
      item.hidden = !can(item.dataset.requiresSection);
    }

    sidebar.innerHTML = `
      <a class="sidebar-brand" href="${me.home}"><small>All Regions</small><strong>Regional Rainfall</strong></a>
      ${sections.join('')}
      <div class="sidebar-user">
        <strong>${escape(me.fullName)}</strong>
        <small>${escape(me.email)} · ${escape(me.roleName)}</small>
        <div class="sidebar-user-actions">
          <a href="/account/password.html"${isActive('/account/password.html') ? ' aria-current="page"' : ''}>Change password</a>
          <button type="button" id="signOut">Sign out</button>
        </div>
      </div>
      <p class="sidebar-source">All Regions: Open-Meteo and ECMWF IFS<br>Inhouse: SAP and Open-Meteo</p>`;

    sidebar.querySelectorAll('.sidebar-toggle').forEach(button => {
      button.addEventListener('click', () => {
        const target = sidebar.querySelector(`#${button.getAttribute('aria-controls')}`);
        const expanded = button.getAttribute('aria-expanded') === 'true';
        if (!expanded && button.classList.contains('sidebar-section-toggle')) {
          sidebar.querySelectorAll('.sidebar-section-toggle').forEach(other => {
            if (other === button) return;
            other.setAttribute('aria-expanded', 'false');
            sidebar.querySelector(`#${other.getAttribute('aria-controls')}`).hidden = true;
          });
        }
        button.setAttribute('aria-expanded', String(!expanded));
        target.hidden = expanded;
      });
    });

    if (integrated) {
      const seasonalityPath = '/weekly-seasonality.html';
      const cumulativePath = '/cumulative-rainfall.html';
      const overviewLink = sidebar.querySelector('#rainfallMenu a:first-child');
      const seasonalityLink = sidebar.querySelector('#rainfallMenu a:nth-child(2)');
      const cumulativeLink = sidebar.querySelector('#rainfallMenu a:nth-child(3)');
      function syncSourceLinks() {
        const inhouse = inhouseOverview ||
          ([seasonalityPath, cumulativePath].includes(path) &&
            new URLSearchParams(location.search).get('data') === 'inhouse');
        overviewLink.href = inhouse ? '/inhouse/?page=overview' : '/';
        const suffix = inhouse ? '?data=inhouse' : '';
        seasonalityLink.href = seasonalityPath + suffix;
        cumulativeLink.href = cumulativePath + suffix;
      }
      document.addEventListener('change', event => {
        if (path === seasonalityPath && event.target.id === 'compareInhouse') {
          const url = new URL(location.href);
          if (event.target.checked) url.searchParams.set('data', 'inhouse');
          else url.searchParams.delete('data');
          history.replaceState(null, '', url);
        }
        syncSourceLinks();
      });
      window.addEventListener('popstate', syncSourceLinks);
      syncSourceLinks();
    }

    sidebar.querySelector('#signOut').addEventListener('click', async () => {
      if (window.plantRainfallHubReset) window.plantRainfallHubReset();  // DWS Hub SDK: forget the user
      await nativeFetch('/api/logout', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' }, body: '{}' });
      location.href = '/login.html';
    });
  }

  window.dashboardSession = fetch('/api/me').then(response => response.ok ? response.json() : null);
  window.dashboardSession.then(me => { if (me) render(me); });
})();
