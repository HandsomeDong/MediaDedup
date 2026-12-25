// Self-contained icons: the WebView and offline NAS UI need no external fonts or CDN.
const symbols = {
  dashboard: 'M3 4a1 1 0 0 1 1-1h5a1 1 0 0 1 1 1v7H3z M14 3h6a1 1 0 0 1 1 1v4h-7z M3 15h7v6H4a1 1 0 0 1-1-1z M14 12h7v8a1 1 0 0 1-1 1h-6z',
  folder: 'M3 7V5a1.5 1.5 0 0 1 1.5-1.5H9l2.5 3h8A1.5 1.5 0 0 1 21 8v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 10h18',
  scan: 'M3 8V5a2 2 0 0 1 2-2h3 M16 3h3a2 2 0 0 1 2 2v3 M21 16v3a2 2 0 0 1-2 2h-3 M8 21H5a2 2 0 0 1-2-2v-3 M6 12h12 M9 8h6M9 16h6',
  layers: 'm12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5',
  shield: 'M12 2.5c3.1 2 5.8 3 8 3.5v6c0 4-3 7.5-8 10-5-2.5-8-6-8-10V6c2.2-.5 4.9-1.5 8-3.5z M8.5 12l2.2 2.2 4.8-5',
  alert: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0 M12 7.8v5M12 16h.01',
  settings: 'M9 4.3 10 2h4l1 2.3 2 1.1 2.5-.2 2 3.5-1.5 2.2v2.2l1.5 2.2-2 3.5-2.5-.2-2 1.1-1 2.3h-4l-1-2.3-2-1.1-2.5.2-2-3.5L4 13.1v-2.2L2.5 8.7l2-3.5L7 5.4z M8.5 12a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0',
  more: 'M4 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0 M11 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0 M18 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0',
  moon: 'M20.5 14A9 9 0 0 1 10 3.5 9 9 0 1 0 20.5 14Z',
  sun: 'M12 2v2 M12 20v2 M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M19 5l-1.5 1.5M6.5 17.5 5 19 M7 12a5 5 0 1 0 10 0 5 5 0 1 0-10 0',
  refresh: 'M20 10a8 8 0 0 0-14-4L3.5 9M3.5 4v5h5 M4 14a8 8 0 0 0 14 4l2.5-3M20.5 20v-5h-5',
  plus: 'M12 5v14M5 12h14',
  upload: 'M12 15V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4',
  download: 'M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4',
  desktop: 'M4 3h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z M12 17v4M7 21h10',
  close: 'm6 6 12 12 M18 6 6 18',
  next: 'm9 5 7 7-7 7',
  arrow: 'M4 12h16M14 6l6 6-6 6',
  server: 'M4 3h16a1 1 0 0 1 1 1v6H3V4a1 1 0 0 1 1-1zM3 14h18v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1zM7 6.5h.1M7 17.5h.1',
  image: 'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z M3 17l5-5 4 4 4-5 5 6 M8 8a1.3 1.3 0 1 0 2.6 0 1.3 1.3 0 1 0-2.6 0',
  video: 'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z M10 8l6 4-6 4z',
  clock: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0 M12 7v5l3.5 2',
  history: 'M3 4v5h5 M3.5 9a9 9 0 1 1 .5 7 M12 7v5l3 2',
  check: 'm5 12 4 4 10-10',
  search: 'M3 10.5a7.5 7.5 0 1 0 15 0 7.5 7.5 0 1 0-15 0 M16 16l5 5',
  lock: 'M5 10h14v10H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v2',
  disk: 'M3 13l3-9h12l3 9 M3 13h18v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z M7 16.5h.1M11 16.5h.1',
  copy: 'M9 8h10a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2Z M3 15V5a2 2 0 0 1 2-2h10',
  play: 'M7 4v16l13-8z'
};

function icon(name) {
  return `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${symbols[name]}"/></svg>`;
}

function themeMode(theme) {
  document.documentElement.dataset.theme = theme;
  const dark = theme === 'dark', label = dark ? '切换到浅色' : '切换到深色';
  $('#theme').innerHTML = icon(dark ? 'sun' : 'moon');
  $('#theme').setAttribute('aria-label', label);
  $('#theme').title = label;
  $('meta[name="theme-color"]').content = dark ? '#101624' : '#f5f7fb';
}

function pageFromHash() {
  const name = location.hash.slice(1);
  return Object.hasOwn(pages, name) ? name : 'dashboard';
}

function navigate(page, push = true) {
  if (!Object.hasOwn(pages, page)) return;
  rememberServerSelection();
  if ($('#more-dialog').open) $('#more-dialog').close();
  if (push && pageFromHash() !== page) history.pushState(null, '', '#' + page);
  state.page = page;
  for (const button of document.querySelectorAll('button[data-page]')) {
    const active = button.dataset.page === page;
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current','page');
    else button.removeAttribute('aria-current');
  }
  $('#more').classList.toggle('active', ['errors','quarantine','settings'].includes(page));
  window.scrollTo(0, 0);
  return render();
}

async function openWindowsClient() {
  if ($('#more-dialog').open) $('#more-dialog').close();
  if (state.page !== 'settings' || !$('#windows-client-panel')) await navigate('settings');
  const panel = $('#windows-client-panel');
  if (panel) {
    panel.focus({preventScroll:true});
    panel.scrollIntoView({block:'start'});
  }
}

function initWorkspace() {
  document.querySelectorAll('[data-icon]').forEach(button => {
    button.insertAdjacentHTML('afterbegin', icon(button.dataset.icon));
  });
  let theme = 'light';
  try { theme = localStorage.getItem('mediadedup.theme') || theme; } catch (_) {}
  themeMode(theme);
  $('#theme').onclick = () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('mediadedup.theme', next); } catch (_) {}
    themeMode(next);
  };
  $('#more-actions').innerHTML = ['quarantine','errors','settings'].map(name =>
    `<button data-page="${name}">${icon(name === 'quarantine' ? 'shield' : name === 'errors' ? 'alert' : name)}${pages[name][0]}${icon('next')}</button>`
  ).join('') + `<button id="mobile-client-shortcut" onclick="openWindowsClient()">${icon('download')}Windows 客户端${icon('next')}</button>`;
  $('#more').onclick = () => $('#more-dialog').showModal();
  $('#more-dialog').addEventListener('click', event => {
    const dialog = event.currentTarget;
    if (event.target === dialog && event.clientY < dialog.getBoundingClientRect().top) dialog.close();
  });
  for (const host of [$('#nav'), $('#more-actions')]) {
    host.addEventListener('click', event => {
      const button = event.target.closest('button[data-page]');
      if (button) navigate(button.dataset.page);
    });
  }
  window.addEventListener('popstate', () => navigate(pageFromHash(), false));
  $('#refresh').onclick = async () => {
    const button = $('#refresh');
    button.disabled = true;
    try { await render(); } finally { button.disabled = false; }
  };
  initLocalUpload();
  navigate(pageFromHash(), false);
}

function emptyState(symbol, title, description = '', action = '') {
  return `<div class="empty-state"><span class="tile-icon">${icon(symbol)}</span><strong>${esc(title)}</strong>${description ? `<p>${esc(description)}</p>` : ''}${action}</div>`;
}

function nameAndParent(path) {
  const parts = String(path || '').split(/[\\/]/).filter(Boolean);
  const name = parts.pop() || '—', parent = parts.pop() || '';
  return `<span class="path-name" title="${esc(path)}"><b>${esc(name)}</b>${parent ? `<small>${esc(parent)}</small>` : ''}</span>`;
}

function previewName(label, path) {
  return `<div class="preview-path"><b>${label}</b>${nameAndParent(path)}
    <details class="file-location"><summary>完整路径</summary><span>${esc(path)}</span></details></div>`;
}

function fileLimit(bytes) {
  return size(bytes).replace('.0 ', ' ');
}

function levelName(level) {
  return ({exact:'完全相同',same_source:'同源文件',possible_edit:'疑似编辑',visually_similar:'画面相似'})[level] || level;
}

function matchTypeName(type) {
  return ({
    byte_identical:'内容一致', rotated_version:'旋转', border_added:'添加边框', cropped_version:'裁剪',
    watermark_or_local_edit:'加水印或局部修改', local_transform:'局部变形', recompressed_or_resized:'重压缩或缩放',
    crop_border_or_watermark:'裁剪、边框或水印', visual_similarity_only:'画面相似', slight_speed_change:'轻微变速',
    intro_or_outro_added_removed:'片头片尾变化', reencoded_or_resized:'重新编码或缩放',
    trimmed_intro_or_outro:'首尾裁剪', clip_inside_longer_video:'视频片段'
  })[type] || type;
}
