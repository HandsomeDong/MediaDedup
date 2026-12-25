// A File is kept in this tab for comparison. Only the extension, position
// and the bytes go to the backend. Local paths never become server paths.
const localCheck = {
  source: 'local', options: null, items: [], skipped: [], projectId: null, within: true,
  phase: 'idle', token: null, xhr: null, stopping: false, current: 0,
  loaded: 0, completedBytes: 0, totalBytes: 0, error: '', filter: 'matches', limit: 40,
  reading: false, clear: false, urls: [], expanded: false, scope: '', report: null, limited: false
};

function uploadBusy() { return ['uploading', 'checking'].includes(localCheck.phase); }
function uploadFinished() { return ['complete', 'stopped', 'failed'].includes(localCheck.phase); }
function canPickFolder() { return 'webkitdirectory' in $('#local-folder'); }
function fileButtons() {
  return `<div class="file-buttons">
    <button class="primary" onclick="pickLocal(false)">${icon('upload')}选择文件</button>
    ${canPickFolder() ? `<button onclick="pickLocal(true)">${icon('folder')}选择文件夹</button>` : ''}
  </div>`;
}

function uploadHero() {
  const u = localCheck;
  const resume = uploadBusy() ? '查看进度' : uploadFinished() ? '查看结果' : u.items.length ? '继续查重' : '';
  return `<div class="upload-hero" ${resume ? '' : 'data-upload-drop'}>
    <div class="hero-copy"><h2>${resume ? '本次本地查重' : '本地上传查重'}</h2>
    <p id="hero-subtitle">${resume ? `已选择 ${u.items.length} 个文件${uploadBusy() ? `，已处理 ${u.current} 个` : ''}` :
      canPickFolder() ? '支持图片、视频和整个文件夹' : '支持一次选择多张图片或多个视频'}</p>
    ${resume ? `<button class="primary" onclick="openLocalCheck()">${resume}${icon('arrow')}</button>` : fileButtons()}
    <div class="hero-note">${icon('shield')}仅清理服务器副本，保留本地原件</div></div>
    <img class="hero-art" src="/assets/media-scan.svg" alt="">
  </div>`;
}

function openLocalCheck() {
  localCheck.source = 'local';
  return navigate('incremental');
}

async function getUploadOptions() {
  if (!localCheck.options) localCheck.options = await api('/upload-checks/options');
  const o = localCheck.options;
  $('#local-files').accept = [...o.image_extensions, ...o.video_extensions, 'image/*', 'video/*'].join(',');
  return o;
}

function pickLocal(folder) {
  if (uploadBusy() || localCheck.reading) return;
  const input = $(folder ? '#local-folder' : '#local-files');
  input.value = '';
  input.click();
}

function initLocalUpload() {
  for (const input of [$('#local-files'), $('#local-folder')]) {
    input.onchange = () => { if (input.files.length) addLocalFiles([...input.files]); };
  }
  getUploadOptions().catch(() => {}); // Selecting a file will retry after an offline start.
  document.addEventListener('dragover', event => {
    if (![...event.dataTransfer.types].includes('Files')) return;
    event.preventDefault();
    const drop = event.target.closest('[data-upload-drop]');
    event.dataTransfer.dropEffect = drop ? 'copy' : 'none';
    if (drop) drop.classList.add('dragging');
  });
  document.addEventListener('dragleave', event => {
    const drop = event.target.closest('[data-upload-drop]');
    if (drop && !drop.contains(event.relatedTarget)) drop.classList.remove('dragging');
  });
  document.addEventListener('drop', async event => {
    if (![...event.dataTransfer.types].includes('Files')) return;
    event.preventDefault();
    const drop = event.target.closest('[data-upload-drop]');
    if (!drop || localCheck.reading || uploadBusy()) return;
    drop.classList.remove('dragging');
    const entries = Array.from(event.dataTransfer.items || [], item => item.webkitGetAsEntry?.()).filter(Boolean);
    if (!entries.length) return addLocalFiles([...event.dataTransfer.files]);
    const files = [];
    localCheck.reading = true;
    try {
      const options = await getUploadOptions();
      for (const entry of entries) await readDroppedEntry(entry, files, options.max_files);
    } catch (error) {
      toast(error.message || '无法读取拖入的文件夹，请使用选择按钮', true);
      return;
    } finally {
      localCheck.reading = false;
    }
    await addLocalFiles(files);
  });
  $('#upload-preview').addEventListener('close', clearPreviewUrls);
  window.addEventListener('pagehide', () => {
    if (uploadBusy()) stopUpload();
  });
}

async function readDroppedEntry(entry, out, limit) {
  if (entry.isFile) {
    if (out.length >= limit) throw Error(`拖入的文件超过 ${limit} 个，请分批选择`);
    const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
    out.push({file, path: entry.fullPath.replace(/^\/+/, '')});
  } else if (entry.isDirectory) {
    const reader = entry.createReader();
    while (true) {
      const entries = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      if (!entries.length) break;
      for (const child of entries) await readDroppedEntry(child, out, limit);
    }
  }
}

async function addLocalFiles(files) {
  const u = localCheck;
  if (uploadBusy() || u.reading) return;
  u.reading = true;
  try {
    const o = await getUploadOptions(), next = [], skipped = [];
    for (const selected of files) {
      const file = selected.file || selected;
      const path = selected.path || file.webkitRelativePath || file.name;
      const ext = file.name.match(/\.[^.]+$/)?.[0].toLowerCase() || '';
      const video = o.video_extensions.includes(ext);
      const limit = video ? o.max_video_bytes : o.max_image_bytes;
      const reason = !video && !o.image_extensions.includes(ext) ? '不支持的格式' :
        !file.size ? '空文件' : file.size > limit ? `超过 ${size(limit)}` : '';
      if (reason) skipped.push({path, reason});
      else next.push({file, path, ext, video, matches: [], error: ''});
    }
    if (next.length + u.items.length > o.max_files) throw Error(`每次最多选择 ${o.max_files} 个媒体文件，请分批查重`);
    if (!next.length && !skipped.length) throw Error('文件夹为空，请选择包含图片或视频的文件夹');
    u.skipped = u.skipped.concat(skipped);
    u.items.push(...next);
    u.error = '';
    u.totalBytes = u.items.reduce((total, item) => total + item.file.size, 0);
    u.limit = 40;
    await openLocalCheck();
  } catch (error) { toast(error.message, true); }
  finally {
    u.reading = false;
    $('#local-files').value = '';
    $('#local-folder').value = '';
  }
}

function removeLocal(index) {
  if (uploadBusy()) return;
  const removed = localCheck.items.splice(index, 1)[0];
  if (removed) localCheck.totalBytes -= removed.file.size;
  if (localCheck.items.length <= 2) localCheck.expanded = false;
  drawUpload();
}

function clearLocal() {
  if (uploadBusy()) return;
  clearPreviewUrls();
  Object.assign(localCheck, {items: [], skipped: [], phase: 'idle', limit: 40, current: 0, expanded:false, scope:'', report:null,
                            projectId:null, within:true,
                            error: '', loaded: 0, completedBytes: 0, totalBytes: 0, filter: 'matches'});
  drawUpload();
  window.scrollTo(0, 0);
}

function sourceTabs() {
  return `<div class="source-tabs" role="group" aria-label="文件来源">
    <button aria-pressed="${localCheck.source === 'local'}" onclick="chooseSource('local')">${icon('upload')}本地上传${uploadBusy() ? '<i class="activity-dot"></i>' : ''}</button>
    <button aria-pressed="${localCheck.source === 'server'}" onclick="chooseSource('server')">${icon('server')}服务器目录</button>
  </div>`;
}

function chooseSource(source) {
  localCheck.source = source;
  render();
}

function skippedNote() {
  const skipped = localCheck.skipped;
  if (!skipped.length) return '';
  return `<details class="skip-note"><summary>已跳过 ${skipped.length} 个文件，未上传</summary>
    ${skipped.slice(0, 50).map(f => `<div>${esc(f.path)} · ${esc(f.reason)}</div>`).join('')}
    ${skipped.length > 50 ? '<small>仅显示前 50 个文件</small>' : ''}</details>`;
}

function localPanel() {
  const u = localCheck, count = u.items.length;
  if (uploadFinished()) return uploadReport();
  if (uploadBusy()) return progressPanel();
  const projects = state.projects.filter(p => Number(p.total_count) > 0);
  if (u.projectId === null || (u.projectId && !projects.some(p => String(p.id) === u.projectId))) {
    const preferred = projects.find(p => Number(p.id) === state.selectedProjectId) || projects[0];
    u.projectId = preferred ? String(preferred.id) : '';
  }
  const canStart = count && (u.projectId || count >= 2);
  const options = projects.map(p =>
    `<option value="${p.id}" ${u.projectId === String(p.id) ? 'selected' : ''}>${esc(p.name)} · ${Number(p.total_count).toLocaleString()} 个文件</option>`).join('');
  const selection = count ? `<div class="panel-head"><h2>已选 ${count} 个文件 <small>${size(u.totalBytes)}</small></h2><button class="text-button" onclick="clearLocal()">清空选择</button></div>
    <div class="file-queue ${u.expanded ? 'expanded' : ''}" id="file-queue">${u.items.slice(0, u.limit).map((row,i) => `<div class="file-row">
      <span class="tile-icon ${row.video ? 'violet' : ''}">${icon(row.video ? 'video' : 'image')}</span>
      <span class="file-name" title="${esc(row.path)}">${row.path.length > 34 ? nameAndParent(row.path) : esc(row.path)}</span>
      <small>${size(row.file.size)}</small><button class="icon-button" aria-label="移除 ${esc(row.path)}" onclick="removeLocal(${i})">${icon('close')}</button>
    </div>`).join('')}${moreUploads(count)}</div>
    ${count > 2 ? `<button class="queue-toggle text-button" aria-controls="file-queue" aria-expanded="${u.expanded}" onclick="toggleQueue(this)">${u.expanded ? '收起' : '展开'}已选列表</button>` : ''}
    <div class="add-more">${fileButtons()}</div>` :
    `<div class="drop-zone"><span class="drop-icon">${icon('upload')}</span>
      <h2>添加要查重的媒体</h2><p class="drag-hint">${canPickFolder() ? '拖入图片、视频或文件夹，也可以从设备选择' : '支持多选图片或视频，当前浏览器无法直接选择文件夹'}</p>
      <p class="touch-hint">${canPickFolder() ? '支持多选图片、视频，或选择整个文件夹' : '此浏览器不支持选择文件夹，可一次选择多个媒体文件'}</p>
      ${fileButtons()}<small>单张图片 ≤ ${fileLimit(u.options.max_image_bytes)} · 单个视频 ≤ ${fileLimit(u.options.max_video_bytes)}</small>
    </div>`;
  return `<div class="upload-layout ${count ? 'has-files' : ''}">
    <div class="panel upload-picker" data-upload-drop>${selection}${skippedNote()}</div>
    <div class="panel check-options">
      <h2>比对范围</h2>
      <div class="field"><label for="upload-project">目标项目</label>
        <select id="upload-project" onchange="localCheck.projectId=this.value;drawUpload()">
          ${options}<option value="" ${!u.projectId ? 'selected' : ''}>仅在所选文件中查重</option>
        </select>
      </div>
      ${u.projectId ? count === 1 ? '' : `<label class="option-check"><input id="compare-within" type="checkbox" ${checked(u.within)} onchange="localCheck.within=this.checked">同时检查所选文件之间的重复</label>` :
      `<p class="section-help">${count < 2 ? '内部查重至少需要两个媒体文件。' : '将检查这些文件之间的重复，不查询项目。'}${!projects.length && count < 2 ? '单个文件需要与已扫描的项目比对。' : ''}</p>
        ${!projects.length ? `<button class="text-button" onclick="navigate('projects')">前往扫描项目 ${icon('arrow')}</button>` : ''}`}
      <div class="check-privacy">${icon('shield')}<span>逐个上传至 <b>${esc(location.host)}</b>，查完即清理服务器副本。不会入库或删除本地原件。</span></div>
      <button id="start-upload" class="primary" ${canStart ? '' : 'disabled'} onclick="startUpload()">${icon('scan')}开始查重${count ? `（${count}）` : ''}</button>
    </div>
  </div>`;
}

function toggleQueue(button) {
  const expanded = $('#file-queue').classList.toggle('expanded');
  localCheck.expanded = expanded;
  button.setAttribute('aria-expanded', String(expanded));
  button.textContent = expanded ? '收起已选列表' : '展开已选列表';
}

function drawUpload() {
  const host = $('#upload-host');
  if (!host || state.page !== 'incremental' || localCheck.source !== 'local') return;
  const scrollTop = $('#file-queue')?.scrollTop || 0;
  const showSkipped = $('.skip-note')?.open;
  host.innerHTML = localPanel();
  if (scrollTop && $('#file-queue')) $('#file-queue').scrollTop = scrollTop;
  if (showSkipped && $('.skip-note')) $('.skip-note').open = true;
}

function moreUploads(total) {
  return localCheck.limit < total ? `<button class="text-button show-more" onclick="localCheck.limit+=80;drawUpload()">加载更多（剩余 ${total - localCheck.limit}）</button>` : '';
}

function progressPanel() {
  const u = localCheck;
  return `<div class="panel progress-panel" role="status">
    <span class="tile-icon">${icon('scan')}</span>
    <h2 id="upload-phase">正在准备查重</h2>
    <p class="upload-scope">${esc(u.scope)}</p>
    <p id="upload-file" class="path-full">${esc(u.items[u.current]?.path)}</p>
    <div class="progress"><i id="upload-bar"></i></div>
    <div class="progress-info"><span id="upload-step"></span><span id="upload-bytes"></span></div>
    <p class="section-help">请保持此页面打开。检查完成的文件已从服务器清理。</p>
    <button onclick="stopUpload()" ${u.stopping ? 'disabled' : ''}>${u.stopping ? '正在取消…' : '取消查重'}</button>
  </div>`;
}

function updateUploadProgress() {
  const u = localCheck;
  const hero = $('#hero-subtitle');
  if (hero) hero.textContent = `已选择 ${u.items.length} 个文件，已处理 ${u.current} 个`;
  if (!$('#upload-phase')) return;
  const item = u.items[u.current], done = Math.min(u.completedBytes + u.loaded, u.totalBytes);
  $('#upload-phase').textContent = u.stopping ? '正在取消' : u.phase === 'checking' ? '正在比对' : '正在上传';
  $('#upload-file').textContent = item?.path || '正在整理结果';
  $('#upload-bar').style.width = (100 * done / u.totalBytes) + '%';
  $('#upload-step').textContent = `第 ${Math.min(u.current + 1,u.items.length)} / ${u.items.length} 个文件`;
  $('#upload-bytes').textContent = `${size(done)} / ${size(u.totalBytes)}`;
}

function sendLocalFile(item, index) {
  const u = localCheck;
  return new Promise((resolve, reject) => {
    const xhr = u.xhr = new XMLHttpRequest();
    xhr.open('POST', `/api/v1/upload-checks/${u.token}/files/${index}?extension=${encodeURIComponent(item.ext)}`);
    xhr.setRequestHeader('Content-Type','application/octet-stream');
    xhr.responseType = 'json';
    xhr.upload.onprogress = event => {
      u.loaded = event.loaded;
      updateUploadProgress();
    };
    xhr.upload.onload = () => {
      u.phase = 'checking';
      u.loaded = item.file.size;
      updateUploadProgress();
    };
    xhr.onload = () => {
      if (xhr.status === 200 && xhr.response?.cleaned) {
        if (xhr.response.candidate_limit_reached) u.limited = true;
        return resolve(xhr.response.matches);
      }
      const reason = xhr.response?.detail || (xhr.status === 413 ? '服务器或代理限制了上传大小' : '查重失败，请重试');
      if ([413, 415, 422].includes(xhr.status) && xhr.response?.detail) {
        item.error = String(reason);
        return resolve([]);
      }
      reject(Error(reason));
    };
    xhr.onerror = () => reject(Error('连接中断，请检查网络后重试'));
    xhr.onabort = () => reject(Error('已取消'));
    xhr.send(item.file);
  });
}

async function startUpload() {
  const u = localCheck;
  if (uploadBusy() || !u.items.length || (!u.projectId && u.items.length < 2)) return;
  const project = state.projects.find(p => String(p.id) === u.projectId);
  u.scope = u.projectId ? `比对项目「${project?.name || u.projectId}」${u.items.length > 1 && u.within ? '，同时检查所选文件之间的重复' : ''}` : '仅在所选文件中查重';
  Object.assign(u, {phase: 'uploading', current: 0, loaded: 0, completedBytes: 0, stopping: false,
                    filter: 'matches', error: '', limit: 40, clear: !state.blurPreviews, limited:false, report:null});
  for (const item of u.items) Object.assign(item, {matches: [], error: ''});
  drawUpload();
  updateUploadProgress();
  window.scrollTo(0, 0);
  try {
    const batch = await api('/upload-checks', {method:'POST', body:JSON.stringify({
      project_id: u.projectId ? Number(u.projectId) : null,
      compare_within: !u.projectId || u.within, file_count: u.items.length
    })});
    u.token = batch.id;
    while (u.current < u.items.length && !u.stopping) {
      const item = u.items[u.current];
      u.phase = 'uploading';
      u.loaded = 0;
      updateUploadProgress();
      item.matches = await sendLocalFile(item, u.current);
      u.completedBytes += item.file.size;
      u.current++;
    }
  } catch (error) {
    if (!u.stopping) u.error = error.message;
  } finally {
    // Successful final files close the index server-side. An interrupted
    // request is followed by an explicit, idempotent cancellation.
    if (u.token && u.current < u.items.length) {
      try { await api('/upload-checks/' + u.token, {method: 'DELETE', keepalive:true}); }
      catch (_) { u.error ||= '未能确认取消，服务器将在连接中断或超时后清理临时副本'; }
    }
    u.xhr = null;
    u.token = null;
    u.phase = u.error ? 'failed' : u.stopping ? 'stopped' : 'complete';
    u.stopping = false;
    if (!u.items.some(item => item.matches.length)) u.filter = u.items.some(item => item.error) ? 'errors' : 'unique';
    if (state.page === 'incremental' && u.source === 'local') {
      drawUpload();
      window.scrollTo(0, 0);
    } else {
      toast(u.error || (u.phase === 'complete' ? '本地查重已完成，可在查重页查看结果' : '本地查重已取消'), !!u.error);
      if (['dashboard','incremental'].includes(state.page)) render({skipHealth:true});
    }
  }
}

function stopUpload() {
  const u = localCheck;
  if (!uploadBusy() || u.stopping) return;
  u.stopping = true;
  u.xhr?.abort();
  drawUpload();
  updateUploadProgress();
}

function reportData() {
  const u = localCheck;
  if (u.report) return u.report;
  const exact = [], similar = [], unique = [], errors = [], matched = new Set();
  for (let i=0; i<u.current; i++) {
    const item = u.items[i];
    if (item.error) errors.push({item, index:i});
    item.matches.forEach((match, j) => {
      matched.add(i);
      if (match.file_index != null) matched.add(match.file_index);
      const bucket = match.level === 'exact' ? exact : similar;
      bucket.push({item, index:i, match, matchIndex:j});
    });
  }
  for (let i=0; i<u.current; i++) {
    if (!matched.has(i) && !u.items[i].error) unique.push({item:u.items[i], index:i});
  }
  u.report = {matches: exact.concat(similar), unique, errors};
  return u.report;
}

function otherPath(match) {
  return match.file_index == null ? match.path : localCheck.items[match.file_index].path;
}

function adjustLocal() {
  Object.assign(localCheck, {phase:'idle', report:null, limit:40});
  for (const item of localCheck.items) item.matches = [];
  drawUpload();
}

function uploadReport() {
  const u = localCheck, data = reportData(), list = data[u.filter];
  const title = u.phase === 'stopped' ? '查重已取消' : u.phase === 'failed' ? '查重中断' :
    data.errors.length === u.current ? '未能读取所选媒体' : '查重完成';
  const status = u.phase === 'complete' ? '服务器临时副本已清理，本地原件保持不变。' :
    '仅展示已处理的文件。服务器会在当前处理结束后清理临时副本。';
  const buttons = [['matches','重复与相似'],['unique','未发现重复'],['errors','失败']].map(([key,label]) =>
    `<button aria-pressed="${u.filter===key}" onclick="localCheck.filter='${key}';localCheck.limit=40;drawUpload()">${label} ${data[key].length}</button>`).join('');
  return `<div class="panel upload-report">
    <div class="report-heading"><span class="tile-icon ${data.errors.length || u.phase !== 'complete' ? 'amber' : 'green'}">${icon(u.phase === 'complete' && !data.errors.length ? 'check' : 'alert')}</span>
      <div class="report-summary"><h2>${title}</h2><p class="upload-scope">${esc(u.scope)}</p><p>已处理 ${u.current} / ${u.items.length} 个文件，找到 ${data.matches.length} 对重复或相似媒体</p></div>
      <div class="report-actions">
        <button onclick="adjustLocal()">调整选择</button>
        ${u.current ? `<button onclick="exportReport()">${icon('download')}导出结果</button>` : ''}
        <button class="primary" onclick="clearLocal()">重新选择</button>
      </div>
    </div>
    ${u.error ? `<div class="banner">${esc(u.error)}</div>` : ''}
    ${u.limited ? '<div class="banner">部分文件已达到候选数量上限，列表和导出结果可能不包含所有重复组合。</div>' : ''}
    <p class="report-note">${icon('shield')}<span>${status}结果仅保留在当前页面，刷新前可导出。</span></p>
    ${skippedNote()}
    <div class="report-filters" role="group" aria-label="筛选查重结果">${buttons}</div>
    <div class="report-list">${list.slice(0,u.limit).map(reportRow).join('') ||
      emptyState(u.filter === 'matches' ? 'layers' : 'image', '此分类暂无记录')}${moreUploads(list.length)}</div>
  </div>`;
}

function reportRow({item,index,match,matchIndex}) {
  if (!match) return `<div class="file-row static"><span class="tile-icon">${icon(item.video ? 'video' : 'image')}</span>
    <span class="file-name">${item.path.length > 34 ? nameAndParent(item.path) : esc(item.path)}</span><small>${esc(item.error || size(item.file.size))}</small></div>`;
  return `<button class="match-row" onclick="openUploadPreview(${index},${matchIndex})">
    <span class="match-percent ${match.level==='exact' ? 'exact' : ''}"><b>${(match.similarity*100).toFixed(1).replace(/\.0$/,'')}%</b>${esc(levelName(match.level))}</span>
    <span class="match-paths"><span><small>本地</small>${item.path.length > 34 ? nameAndParent(item.path) : esc(item.path)}</span><span><small>${match.file_index == null ? '项目' : '本地'}</small>${otherPath(match).length > 34 ? nameAndParent(otherPath(match)) : esc(otherPath(match))}</span></span>
    ${icon('next')}</button>`;
}

function clearPreviewUrls() {
  $('#upload-preview').querySelectorAll('video').forEach(video => video.pause());
  for (const url of localCheck.urls) URL.revokeObjectURL(url);
  localCheck.urls = [];
  $('#upload-preview').replaceChildren();
}

function openUploadPreview(index, matchIndex) {
  clearPreviewUrls();
  const u = localCheck, item = u.items[index], match = item.matches[matchIndex], dialog = $('#upload-preview');
  const view = (row, label, path) => {
    const url = row ? URL.createObjectURL(row.file) : `/api/v1/media/${match.media_id}/content?project_id=${match.project_id}`;
    if (row) u.urls.push(url);
    const fallback = 'this.parentElement.textContent="此格式无法在浏览器中预览"';
    const media = item.video ? `<video ${u.clear ? 'controls' : ''} muted playsinline preload="metadata" src="${url}" onerror='${fallback}'></video>` :
      `<img src="${url}" alt="${label}预览" onerror='${fallback}'>`;
    return `<div class="preview-card"><div class="preview-media ${u.clear ? '' : 'obscured'}">${media}</div>
      ${previewName(label,path)}</div>`;
  };
  const compare = item.video ?
    `<button id="upload-sync" onclick="playUploadedPair(${index},${matchIndex})" ${u.clear ? '' : 'hidden'}>${match.left_range_ms ? '从匹配处播放' : '同步播放'}</button>` :
    `<button id="upload-overlay-toggle" aria-pressed="false" onclick="toggleUploadOverlay()" ${u.clear ? '' : 'hidden'}>叠图对比</button>`;
  dialog.innerHTML = `<div class="panel-head"><h2 id="upload-preview-title">${esc(levelName(match.level))} · ${(match.similarity*100).toFixed(1)}%</h2>
    <button class="icon-button" aria-label="关闭预览" onclick="this.closest('dialog').close()">${icon('close')}</button></div>
    <div class="preview-grid">${view(item, 'A · 本地', item.path)}${view(u.items[match.file_index], match.file_index == null ? 'B · 项目' : 'B · 本地', otherPath(match))}</div>
    <div id="upload-overlay" hidden></div>
    <p class="match-metrics">${esc(matchTypeName(match.duplicate_type))} · ${esc(match.evidence)}</p>
    <div class="dialog-actions">
      ${match.media_id ? `<button onclick="revealOrCopyPath(this.dataset.path)" data-path="${esc(match.path)}">定位项目文件</button>` : ''}
      ${compare}
      <button class="primary" onclick="toggleUploadBlur(this)">${u.clear ? '模糊预览' : '清晰预览'}</button>
    </div>`;
  const sync = $('#upload-sync');
  if (sync) {
    const playLabel = sync.textContent;
    const videos = dialog.querySelectorAll('video');
    const update = () => { sync.textContent = [...videos].some(v => !v.paused) ? '全部暂停' : playLabel; };
    for (const video of videos) {
      video.addEventListener('play', update);
      video.addEventListener('pause', update);
    }
  }
  dialog.showModal();
}

function toggleUploadBlur(button) {
  localCheck.clear = !localCheck.clear;
  if (!localCheck.clear && !$('#upload-overlay').hidden) toggleUploadOverlay();
  const tool = $('#upload-sync') || $('#upload-overlay-toggle');
  if (tool) tool.hidden = !localCheck.clear;
  $('#upload-preview').querySelectorAll('video').forEach(video => {
    if (!localCheck.clear) video.pause();
    video.controls = localCheck.clear;
  });
  button.textContent = localCheck.clear ? '模糊预览' : '清晰预览';
  document.querySelectorAll('#upload-preview .preview-media').forEach(node => node.classList.toggle('obscured', !localCheck.clear));
}

function toggleUploadOverlay() {
  const host = $('#upload-overlay'), grid = $('#upload-preview .preview-grid'), button = $('#upload-overlay-toggle');
  const show = host.hidden;
  if (show) {
    const [left, right] = grid.querySelectorAll('img');
    if (!left?.naturalWidth || !right?.naturalWidth) return toast('请等两张图片均加载完成后再试', true);
    host.innerHTML = `<div class="overlay-box"></div><div class="compare-controls">
      <span>文件 A</span>
      <input type="range" aria-label="调节两图分界位置" min="0" max="100" value="50"
             oninput="setOverlay(this.value,'#upload-overlay .top-image')">
      <span>文件 B</span></div>`;
    const top = left.cloneNode();
    top.classList.add('top-image');
    host.firstElementChild.style.aspectRatio = `${left.naturalWidth} / ${left.naturalHeight}`;
    host.firstElementChild.append(right.cloneNode(), top);
  } else host.replaceChildren();
  host.hidden = !show;
  grid.hidden = show;
  button.textContent = show ? '分开查看' : '叠图对比';
  button.setAttribute('aria-pressed', String(show));
}

function playUploadedPair(index, matchIndex) {
  const videos = [...$('#upload-preview').querySelectorAll('video')];
  if (videos.length !== 2) return toast('请先确认浏览器能预览这两个视频', true);
  if (videos.some(video => !video.paused)) return videos.forEach(video => video.pause());
  const match = localCheck.items[index].matches[matchIndex];
  return playVideoPair(videos[0], videos[1], match.left_range_ms?.[0] || 0, match.right_range_ms?.[0] || 0, match.time_scale_ratio);
}

async function exportReport() {
  const data = reportData(), parts = ['\ufeff'];
  let chunk = '';
  const cell = value => {
    const text = String(value ?? '').replace(/"/g,'""');
    return '"' + (/^\s*[=+@-]|^[\t\r\n]/.test(text) ? "'" : '') + text + '"';
  };
  const append = row => {
    chunk += row.map(cell).join(',') + '\r\n';
    if (chunk.length > 256 * 1024) { parts.push(chunk); chunk = ''; }
  };
  append(['本地文件','比对来源','比对文件','判定','相似度','依据','比对范围']);
  for (const {item,match} of data.matches) append([item.path, match.file_index == null ? '项目' : '本地',
    otherPath(match),levelName(match.level), (match.similarity*100).toFixed(1)+'%', match.evidence,localCheck.scope]);
  for (const {item} of [...data.unique, ...data.errors]) append([item.path,'','',item.error ? '失败' : '未发现重复','',item.error,localCheck.scope]);
  for (const skipped of localCheck.skipped) append([skipped.path,'','','未上传','',skipped.reason,'']);
  if (localCheck.limited) append(['','','','提示','','部分文件已达到候选数量上限','']);
  if (localCheck.phase !== 'complete') append(['','','','提示','','查重未完成，仅导出已处理的文件','']);
  parts.push(chunk);
  if (hasWindowsClientBridge()) {
    try {
      const client = await window.pywebview.api.client_info?.();
      if (!client?.report_downloads) {
        // Older Windows shells silently cancel downloads. Let the user
        // explicitly opt into copying the current report without re-uploading.
        if (confirm('此版本的 Windows 客户端无法下载 CSV。要将本次结果（含文件名和路径）复制到剪贴板吗？')) {
          await writeClipboard(parts.join(''));
          toast('查重结果已复制，可粘贴并保存为 CSV');
        }
        return;
      }
    } catch (error) {
      return toast(error.message || '客户端无法导出结果', true);
    }
  }
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob(parts, {type:'text/csv;charset=utf-8'}));
  link.download = 'MediaDedup-查重结果.csv';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
