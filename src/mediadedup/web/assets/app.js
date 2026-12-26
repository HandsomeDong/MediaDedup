const state = {
  page: 'dashboard', health: null, projects: [], selectedProjectId: null,
  duplicateView: 'raw', duplicateMediaType: 'all', selectedMatches: new Set(), selectedDetail: null,
  duplicateScopeType: 'project', duplicateScopeId: null, duplicateScopes: null,
  duplicateItems: [], duplicateGroups: [], duplicatePage: null, duplicateLoading: false,
  duplicateThreshold: null, duplicateLoadError: '', duplicateRequestController: null,
  duplicateRequestPromise: null, duplicateDesktopScrollTop: 0, duplicateMobileScrollTop: 0,
  duplicateWindowStart: 0,
  duplicateGroupPages: new Map(), openDuplicateGroups: new Set(), selectedDuplicateGroups: new Set(),
  duplicateGroupControllers: new Map(), duplicateGroupErrors: new Map(),
  previewClear: false, blurPreviews: true, selectedBatchId: null, selectedIncrementalMatch: null,
  serverDraft: {projectId:null, start:'', paths:''}, newestBatchId:0, pendingBatch:null, startingBatch:false,
  selectedErrorId: null, selectedErrorPath: null, selectedQuarantineId: null, projectRates: new Map(),
  renderedPage: null, renderRevision: 0, projectPicker: null, incrementalPicker: null,
  projectActionPicker: null
};

const pages = {
  dashboard: ['媒体概览', '查看媒体库状态，快速开始一次查重'],
  projects: ['扫描项目', '管理服务器上的媒体目录与扫描任务'],
  incremental: ['增量查重', '临时比对本地媒体，或选择服务器上的文件'],
  duplicates: ['重复组', '选择一条记录对比文件，勾选多条可批量处理'],
  quarantine: ['隔离区', '恢复隔离文件并查看操作记录'],
  errors: ['错误记录', '检查扫描、任务与文件操作中的异常'],
  settings: ['设置', '管理存储位置、匹配策略与预览偏好']
};

const $ = selector => document.querySelector(selector);
const esc = value => String(value == null ? '' : value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const checked = value => value ? 'checked' : '';
let toastTimer = null;

async function api(path, options = {}) {
  const response = await fetch('/api/v1' + path, {
    headers: {'Content-Type': 'application/json', ...(options.headers || {})}, ...options
  });
  if (!response.ok) {
    let detail = await response.text();
    try { detail = JSON.parse(detail).detail; } catch (_) {}
    throw Error(detail || response.statusText);
  }
  return response.status === 204 ? null : response.json();
}

function hasWindowsClientBridge(){return !!(window.pywebview&&window.pywebview.api&&window.pywebview.api.reveal_path);}
function locationActionLabel(subject='文件'){return `打开${subject}所在文件夹`;}
function deletionIsPermanent(){return !!(state.health&&state.health.file_deletion_mode==='permanent');}
function deletionModeLabel(){return deletionIsPermanent()?'永久删除':'移入回收站';}
function deletionWarning(countText){return deletionIsPermanent()?`${countText}\n\nLinux 服务端将直接永久删除这些内容，此操作无法撤销、无法从回收站恢复。`:`${countText}\n\n文件将移入系统回收站，不会永久删除。`;}
async function writeClipboard(text){if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(text);return;}const area=document.createElement('textarea');area.value=text;area.style.position='fixed';area.style.opacity='0';document.body.appendChild(area);area.select();const copied=document.execCommand('copy');area.remove();if(!copied)throw Error('浏览器未允许复制，请使用 HTTPS 或手工复制');}
function isAbsoluteWindowsPath(path){return /^[A-Za-z]:[\\/]/.test(String(path))||/^\\\\[^\\]+\\[^\\]+/.test(String(path));}
async function mappedWindowsPath(serverPath){const result=await api('/storage/windows-client-path',{method:'POST',body:JSON.stringify({path:serverPath})});if(result.available&&result.path)return result.path;if(isAbsoluteWindowsPath(serverPath))return serverPath;throw Error('该文件所在根目录尚未配置 Windows 访问路径，且原路径不是 Windows 绝对路径');}
function windowsParentPath(path){const normalized=String(path).replace(/\/+$/,'').replace(/\\+$/,'');const index=normalized.lastIndexOf('\\');return index>1?normalized.slice(0,index):normalized;}
function windowsFolderFileUrl(path){const folder=windowsParentPath(path);if(/^[A-Za-z]:\\/.test(folder)){const drive=folder.slice(0,2),rest=folder.slice(3).split('\\').filter(Boolean).map(encodeURIComponent).join('/');return `file:///${drive}/${rest}`;}const parts=folder.replace(/^\\+/,'').split('\\').filter(Boolean);return `file://${parts.map(encodeURIComponent).join('/')}`;}
async function revealOrCopyPath(serverPath){try{if(hasWindowsClientBridge()){const result=await window.pywebview.api.reveal_path(serverPath);if(!result||!result.ok)throw Error(result&&result.error?result.error:'Windows 客户端无法打开资源管理器');toast(result.selected===false?'文件已移动或不存在，已打开最近仍可访问的父文件夹':'已在 Windows 资源管理器中定位文件');return;}const clientPath=await mappedWindowsPath(serverPath),folderPath=windowsParentPath(clientPath),fileUrl=windowsFolderFileUrl(clientPath);await writeClipboard(folderPath);const opened=window.open(fileUrl,'_blank');if(opened)try{opened.opener=null;}catch(_error){}toast('已请求浏览器打开资源管理器；若被浏览器拦截，文件夹路径已复制');}catch(error){toast(error.message,true);}}

function toast(message, bad = false) {
  const element = $('#toast');
  // Modal dialogs live in the browser top layer. A regular fixed element
  // outside the dialog stays behind its backdrop regardless of z-index.
  const dialogs = [...document.querySelectorAll('dialog[open]')];
  const host = dialogs.length ? dialogs[dialogs.length - 1] : document.body;
  if (element.parentElement !== host) host.appendChild(element);
  element.textContent = message;
  element.style.borderColor = bad ? '#a83f52' : '#376285';
  element.setAttribute('role', bad ? 'alert' : 'status');
  element.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => element.classList.remove('show'), 3800);
}

function size(value) {
  if (value == null) return '—';
  const units = ['B','KiB','MiB','GiB','TiB']; let index = 0; value = Number(value);
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index++; }
  return `${value.toFixed(index ? 1 : 0)} ${units[index]}`;
}

function localTime(value) {
  if (!value) return '—';
  const text = String(value); const utc = /Z$|[+-]\d\d:\d\d$/.test(text) ? text : text.replace(' ', 'T') + 'Z';
  const date = new Date(utc); return Number.isNaN(date.getTime()) ? text : date.toLocaleString();
}

function duration(ms) {
  if (ms == null) return '—';
  const seconds = Math.round(Number(ms) / 1000); const h = Math.floor(seconds / 3600);
  const m = Math.floor(seconds % 3600 / 60); const s = seconds % 60;
  return h ? `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}` : `${m}:${String(s).padStart(2,'0')}`;
}

function etaText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '正在估算…';
  if (seconds < 60) return `预计剩余约 ${Math.max(1, Math.round(seconds))} 秒`;
  if (seconds < 3600) return `预计剩余约 ${Math.round(seconds / 60)} 分钟`;
  const hours = Math.floor(seconds / 3600), minutes = Math.round((seconds % 3600) / 60);
  return `预计剩余约 ${hours} 小时${minutes ? ` ${minutes} 分钟` : ''}`;
}

function projectEta(project) {
  const id = Number(project.id), done = Number(project.scan_progress_done || 0), total = Number(project.scan_progress_total || 0);
  if (!total || !['scanning','retrying','waiting_for_storage','paused'].includes(project.scan_state)) return '';
  const now = Date.now() / 1000, previous = state.projectRates.get(id);
  let rate = previous ? previous.rate : undefined;
  if (previous && done > previous.done && now > previous.time) {
    const sample = (now - previous.time) / (done - previous.done);
    rate = rate == null ? sample : rate * .75 + sample * .25;
  }
  if (!previous || done !== previous.done) state.projectRates.set(id, {done, time: now, rate});
  if (done >= total) return '即将完成';
  if (project.scan_state === 'paused') return rate ? `已暂停；${etaText(rate * (total - done))}` : '已暂停';
  return rate ? etaText(rate * (total - done)) : '正在估算…';
}

function statusPill(value) {
  const ok = ['available','completed','idle','online'].includes(value);
  const bad = ['failed','error','permission_denied'].includes(value);
  const labels = {available:'可用',completed:'已完成',idle:'空闲',online:'在线',scanning:'扫描中',
    running:'运行中',paused:'已暂停',cancelling:'取消中',cancelled:'已取消',failed:'失败',error:'错误',
    waiting_for_storage:'等待存储',retrying:'正在重试',permission_denied:'权限不足',
    root_missing:'目录不存在',storage_offline:'存储离线'};
  return `<span class="pill ${ok ? 'ok' : bad ? 'bad' : 'warn'}" title="${esc(value || '')}">${esc(labels[value] || value || '—')}</span>`;
}

function table(headers, rows, className = '') {
  return `<div class="table-wrap ${className}"><table><thead><tr>${headers.map(h => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('') || `<tr><td colspan="${headers.length}" class="empty">暂无数据</td></tr>`}</tbody></table></div>`;
}

function enhanceResponsiveTables() {
  document.querySelectorAll('.table-wrap table').forEach(tableElement => {
    const labels = [...tableElement.querySelectorAll('thead th')].map(cell => cell.textContent.trim());
    tableElement.querySelectorAll('tbody tr:not(.virtual-spacer)').forEach(row => {
      [...row.children].forEach((cell, index) => {
        if (!cell.hasAttribute('colspan')) cell.dataset.label = labels[index] || '';
      });
    });
  });
}

function ensureHeaderTools() {
  const header = document.querySelector('main>header'), refresh = $('#refresh');
  if (!header || !refresh) return;
  let tools = header.querySelector('.header-tools');
  if (!tools) {
    tools = document.createElement('div');
    tools.className = 'header-tools';
    header.appendChild(tools);
  }
  if (!$('#mobile-status-dot')) tools.insertAdjacentHTML('afterbegin', '<div class="mobile-server-state"><i id="mobile-status-dot"></i><span><b id="mobile-server-label">连接中</b><small id="mobile-server-address">—</small></span></div>');
  if (refresh.parentElement !== tools) tools.appendChild(refresh);
}

function setServerIdentity(status, label) {
  ensureHeaderTools();
  ['#status-dot','#mobile-status-dot'].forEach(selector => { const dot=$(selector); if(dot)dot.className=status; });
  $('#server-label').textContent = label;
  $('#mobile-server-label').textContent = status === 'ok' ? '在线' : status === 'bad' ? '离线' : '连接中';
  $('.mobile-server-state').title = label + ' · ' + location.host;
  ['#server-address','#mobile-server-address'].forEach(selector => { const node=$(selector); if(node)node.textContent=location.host||location.origin; });
}

let healthRequest = null;
function checkHealth() {
  if (!healthRequest) healthRequest = refreshHealth().finally(() => { healthRequest = null; });
  return healthRequest;
}

async function refreshHealth() {
  if (!state.health) {
    setServerIdentity('', '正在连接后端…');
    api('/health/live').then(info => {
      if (!state.health && $('#status-dot').className === '')
        setServerIdentity('ok', `服务器在线 · v${info.server_version}`);
    }).catch(() => {}); // The full health check reports failures below.
  } else ensureHeaderTools();
  try {
    state.health = await api('/health');
    setServerIdentity('ok', `服务器在线 · v${state.health.server_version}`);
    const storage = $('.storage-summary');
    if (storage) storage.innerHTML = storageInfo(storage.dataset.bytes);
    const bad = (state.health.storage_roots || []).filter(item => item.storage_state !== 'available');
    const banner = $('#storage-banner');
    if (bad.length) { banner.classList.remove('hidden'); banner.textContent = `有 ${bad.length} 个媒体根目录不可用。扫描进度会保留，并等待存储恢复。`; }
    else banner.classList.add('hidden');
  } catch (error) {
    setServerIdentity('bad', '后端不可用');
    $('#storage-banner').classList.remove('hidden'); $('#storage-banner').textContent = `无法连接后端：${error.message}`;
  }
}

function storageInfo(bytes) {
  const status = state.health ? statusPill(state.health.database_writable ? 'available' : 'error') : '<small>正在检查…</small>';
  const version = (state.health?.feature_version || '—').replace('image:', '图片 v').replace(',video:', ' · 视频 v');
  return `<div class="panel-head"><h2>存储与服务</h2>${status}</div>
    <div class="storage-row">${icon('disk')}媒体库大小 <b>${size(bytes)}</b></div>
    <div class="storage-row">${icon('server')}数据盘可用 <b>${size(state.health?.free_disk_space)}</b></div>
    <div class="storage-row">${icon('scan')}特征版本 <b>${esc(version)}</b></div>`;
}

function focusProjectControls() {
  if (state.page !== 'projects' || !window.matchMedia('(max-width: 900px)').matches) return;
  $('.project-controls')?.scrollIntoView({block:'start'});
}

async function openProject(id) {
  state.selectedProjectId = Number(id);
  await navigate('projects');
  focusProjectControls();
}

function projectLink(project) {
  return `<button class="project-link" onclick="openProject(${project.id})">
    <span class="tile-icon">${icon('folder')}</span>
    <span class="project-label"><b>${esc(project.name)}</b>
      <small>${Number(project.total_count).toLocaleString()} 个文件 · ${size(project.total_bytes)}</small></span>
    ${project.active_job_id ? statusPill(project.scan_state) : icon('next')}</button>`;
}

async function dashboard() {
  const [data, projects, tasks] = await Promise.all([api('/dashboard'),api('/projects'),api('/tasks?limit=30')]);
  const stats = [
    ['媒体文件',data.media_count,'image','blue','projects'],
    ['重复文件对',data.duplicate_count,'layers','violet','duplicates'],
    ['待处理',data.pending_count,'clock','amber','projects'],
    ['扫描失败',data.failed_count,'alert','rose','errors']
  ];
  const sorted = projects.sort((a,b) => Number(!!b.active_job_id)-Number(!!a.active_job_id) ||
     (b.last_scanned_at || '').localeCompare(a.last_scanned_at || ''));
  const create = `<button onclick="newProject()">${icon('plus')}新建项目</button>`;
  const overview = sorted.length ? `<div class="project-links">${sorted.slice(0,3).map(projectLink).join('')}</div>` :
    emptyState('folder','还没有扫描项目','添加服务器上的媒体目录，建立可供比对的媒体库。',create);
  return `<div class="dashboard-grid">
    <div class="cards">${stats.map(([label,value,symbol,color,page]) =>
      `<button class="card" onclick="navigate('${page}')">
         <span class="tile-icon ${color}">${icon(symbol)}</span>
         <span><small>${label}</small><strong class="metric">${Number(value).toLocaleString()}</strong></span>
       </button>`).join('')}</div>
    ${uploadHero()}
    <div class="panel project-summary">
      <div class="panel-head"><h2>扫描项目 <small>${data.project_count}</small></h2>
        <button class="text-button" onclick="navigate('projects')">查看全部 ${icon('next')}</button></div>${overview}
    </div>
    ${tasksPanel(tasks)}
    <div class="panel storage-summary" data-bytes="${Number(data.media_bytes)}">${storageInfo(data.media_bytes)}</div>
  </div>`;
}

function tasksPanel(rows) {
  const phases = {inventory:'盘点文件',features:'提取特征',completed:'已完成',pending:'等待中'};
  const modes = {project_full:'全量扫描',project_incremental:'增量查重',project_add:'追加入库',full:'全量扫描',incremental:'增量查重'};
  const items = rows.map(item => {
    const total = Number(item.total_count), count = Number(item.processed_count);
    const isDone = item.status === 'completed';
    const controllable = ['running','waiting_for_storage','retrying','paused'].includes(item.status);
    const progress = isDone ? `${total.toLocaleString()} 个文件` :
      `${phases[item.phase] || '处理中'}${total ? ` · ${count} / ${total}` : ''}`;
    const paused = item.status === 'paused';
    const controls = controllable ? `<div class="task-controls" role="group" aria-label="操作任务 #${item.id}">
      <button class="small" onclick="taskAction(${item.id},'${paused ? 'resume' : 'pause'}')">${paused ? '恢复' : '暂停'}</button>
      <button class="small danger" onclick="taskAction(${item.id},'cancel')">取消</button></div>` : '';
    return `<div class="task-row">
      <span class="tile-icon ${isDone ? 'green' : item.status === 'failed' ? 'rose' : ''}">${icon(isDone ? 'check' : 'scan')}</span>
      <div class="task-label"><b>${esc(item.project_name || '全库')}</b><small>#${item.id} · ${modes[item.mode] || '扫描任务'} · ${progress}</small>
        ${!isDone && total && item.status==='running' ? `<div class="progress"><i style="width:${Math.min(100, count/total*100)}%"></i></div>` : ''}</div>
      <time>${localTime(item.created_at)}</time>
      ${statusPill(item.status)}${controls}
    </div>`;
  }).join('');
  return `<div class="panel recent-tasks"><div class="panel-head"><h2>最近任务</h2></div>
    ${rows.length ? `<div class="task-list">${items}</div>` : emptyState('history','暂无扫描任务','项目扫描和服务器增量查重的进度将显示在这里。')}
    </div>`;
}

async function taskAction(id, action) {
  if (action === 'cancel' && !confirm(`取消扫描任务 #${id}？`)) return;
  try {
    await api(`/tasks/jobs/${id}/${action}`, {method:'POST'});
    toast(`任务 #${id} 操作已提交`); await render({skipHealth:true});
  }
  catch (error) { toast(error.message, true); }
}

async function selectProject(id) {
  state.selectedProjectId = Number(id);
  document.querySelectorAll('.project-controls details').forEach(item => { item.open = false; });
  await render({skipHealth:true});
  focusProjectControls();
}
function selectedProject() { return state.projects.find(item => Number(item.id) === Number(state.selectedProjectId)); }

function projectRow(project) {
  const active = !!project.active_job_id;
  const done = active ? Number(project.scan_progress_done || 0) : Number(project.total_count || 0);
  const total = active ? Number(project.scan_progress_total || 0) : done;
  const percent = total ? Math.min(100, done / total * 100) : 0;
  const note = active ? projectEta(project) : '项目当前累计文件数';
  const path = active ? project.current_scan_path : project.last_scan_error;
  return `<button class="project-item" aria-pressed="${Number(project.id)===state.selectedProjectId}" onclick="selectProject(${project.id})">
    <span class="project-line"><span class="tile-icon">${icon('folder')}</span>
      <span class="project-label"><b>${esc(project.name)}</b><small title="${esc(project.path)}">${esc(project.path)}</small></span>
      ${statusPill(project.storage_state==='available' ? project.scan_state : project.storage_state)}</span>
    <span class="project-line stats"><span title="${esc(note)}">${active ? `${done.toLocaleString()} / ${total.toLocaleString()}` : `${total.toLocaleString()} 个文件 · ${size(project.total_bytes)}`}</span>
      <span>${esc(active ? note : project.last_scanned_at ? localTime(project.last_scanned_at) : '尚未扫描')}</span>
    </span>
    ${active ? `<span class="progress"><i style="width:${percent}%"></i></span>` : ''}
    ${path ? `<small class="path-full">${esc(path)}</small>` : ''}
  </button>`;
}

function projectResults() {
  state.duplicateScopeType = 'project';
  state.duplicateScopeId = state.selectedProjectId;
  resetDuplicatePaging();
  navigate('duplicates');
}

async function projects() {
  state.projects = await api('/projects?probe=true');
  if (!selectedProject()) state.selectedProjectId = state.projects.length ? Number(state.projects[0].id) : null;
  const project = selectedProject();
  const create = `<button class="primary" onclick="newProject()">${icon('plus')}新建项目</button>`;
  if (!project) {
    return `<div class="panel project-start">${emptyState('folder','创建第一个扫描项目',
      '选择服务器上的媒体目录。扫描完成后，就可以用本地文件与项目比对。',create)}
      <button class="text-button" onclick="navigate('settings')">设置媒体根目录 ${icon('next')}</button></div>`;
  }
  const exclusions = await api(`/projects/${project.id}/exclusions`);
  const canPause = ['scanning','waiting_for_storage','retrying'].includes(project.scan_state);
  const canResume = project.scan_state === 'paused';
  const canCancel = canPause || canResume || project.scan_state === 'cancelling';
  const canScan = ['idle','completed','cancelled','error','failed'].includes(project.scan_state);
  return `<div class="projects-layout">
    <div class="panel project-browser"><div class="panel-head"><h2>项目列表 <small>${state.projects.length}</small></h2>${create}</div>
      <div class="project-items">${state.projects.map(projectRow).join('')}</div>
    </div>
    <div class="panel project-controls">
      <div class="panel-head"><h2>${esc(project.name)}</h2>${statusPill(project.storage_state)}</div>
      <div class="project-path">${esc(project.path)}</div>
      <div class="toolbar project-primary">
        ${canScan ? `<button class="primary" onclick="scanProject()">${icon('scan')}全量扫描</button>` : ''}
        ${canPause ? '<button class="primary" onclick="pauseProject()">暂停扫描</button>' : ''}
        ${canResume ? '<button class="primary" onclick="resumeProject()">恢复扫描</button>' : ''}
        ${canCancel ? '<button class="danger" onclick="cancelProject()">取消任务</button>' : ''}
        <button onclick="projectResults()">${icon('layers')}查看重复组</button>
      </div>
      <div class="action-section"><strong>追加入库</strong>
        <p class="section-help">选择已放入项目目录的内容，扫描并加入项目。</p>
        <div class="toolbar"><button onclick="addProjectPaths('file')">${icon('plus')}新增文件</button>
          <button onclick="addProjectPaths('folder')">${icon('folder')}新增文件夹</button></div>
      </div>
      <details class="action-section"><summary>扫描排除项（${exclusions.length}）</summary>
        <div class="toolbar"><button onclick="addExclusions('file')">排除文件</button><button onclick="addExclusions('folder')">排除文件夹</button></div>
        <div class="path-list">${exclusions.map(item => `<div class="path-row"><label><input type="checkbox" class="exclusion-check" value="${item.id}"> ${item.path_type === 'folder' ? '文件夹' : '文件'} · ${esc(item.absolute_path)}</label></div>`).join('')}</div>
        ${exclusions.length ? '<button class="small" onclick="removeExclusions()">取消选中的排除项</button>' : ''}
      </details>
      <details class="action-section"><summary>项目设置</summary>
        <div class="toolbar"><button onclick="renameProject()">重命名项目</button><button onclick="relocateProject()">修改项目地址</button></div>
        <p class="section-help">删除项目记录不会删除磁盘媒体。</p><button class="danger" onclick="deleteProject()">删除项目记录</button>
      </details>
      <details class="action-section danger-zone"><summary>删除项目内的媒体文件</summary>
        <p class="section-help">服务器将${deletionModeLabel()}并清除对应的媒体库记录。</p>
        <div class="toolbar"><button class="danger" onclick="recycleProjectPaths('file')">删除文件</button><button class="danger" onclick="recycleProjectPaths('folder')">删除文件夹</button></div>
      </details>
    </div>
  </div>`;
}

async function openProjectDialog(mode) {
  const project = mode === 'relocate' ? selectedProject() : null;
  if (mode === 'relocate' && !project) return toast('请先选择项目',true);
  try {
    const roots = await api('/storage/media-roots');
    state.projectPicker = {mode, selectedPath: project ? project.path : '', projectId: project ? project.id : null};
    const rootButtons = roots.map(root => `<button class="directory-button" ${root.exists&&root.readable?'':'disabled'} data-path="${esc(root.path)}" onclick="browseProjectPath(this.dataset.path)"><b>${esc(root.name)}</b><br><small>${esc(root.path)}</small><div class="root-status ${root.exists&&root.readable?'':'bad'}">${root.exists ? (root.readable?'可以访问':'没有读取权限') : '当前不存在/未挂载'}</div></button>`).join('');
    $('#project-dialog-content').innerHTML = `<h2>${mode==='create'?'新建扫描项目':'修改项目地址'}</h2>
      ${mode==='create'?'<div class="field"><label>项目名称（例如：家庭照片、电影收藏）</label><input id="project-name" maxlength="120" placeholder="请输入便于识别的项目名称"></div>':`<p>项目：<b>${esc(project.name)}</b></p>`}
      <div class="field"><label>从设置允许的媒体根目录中选择</label><div class="directory-roots">${rootButtons||'<div class="empty">尚未配置媒体根目录。请先到设置页面填写后端可访问的媒体根目录。</div>'}</div></div>
      <div id="directory-browser" class="directory-browser"><div class="muted">点击上面的根目录后，可逐级进入文件夹。当前文件夹本身就是最终可选路径。</div></div>
      <div class="field"><label>高级：手工填写后端绝对路径</label><input id="project-manual-path" value="${esc(project?project.path:'')}" placeholder="本机示例 D:\\Media；Docker/NAS 示例 /media/photos"></div>
      <div class="selected-directory">当前选择：<span id="project-selected-path">${esc(project?project.path:'尚未选择')}</span></div>
      <div class="dialog-actions"><button onclick="openStorageSettings()">前往存储设置</button><button onclick="closeProjectDialog()">取消</button><button class="primary" onclick="submitProjectDialog()">${mode==='create'?'创建项目':'应用新路径'}</button></div>`;
    $('#project-dialog').showModal();
    const first = roots.find(root => root.exists && root.readable);
    if (first && !project) browseProjectPath(first.path);
  } catch(error) { toast(error.message,true); }
}
async function browseProjectPath(path) {
  const browser = $('#directory-browser'); if(!browser)return;
  browser.innerHTML='<div class="empty">正在读取目录…</div>';
  try {
    const data=await api(`/storage/browse?path=${encodeURIComponent(path)}`);
    state.projectPicker.selectedPath=data.path; $('#project-selected-path').textContent=data.path; $('#project-manual-path').value=data.path;
    const parent=data.parent?`<button data-path="${esc(data.parent)}" onclick="browseProjectPath(this.dataset.path)">⬆ 返回上一级</button>`:'';
    const directories=data.directories.map(item=>`<button class="directory-button" data-path="${esc(item.path)}" onclick="browseProjectPath(this.dataset.path)">📁 ${esc(item.name)}</button>`).join('');
    browser.innerHTML=`<div class="path-full"><b>当前目录</b><br>${esc(data.path)}</div><div class="toolbar" style="margin-top:10px">${parent}<button class="primary" onclick="selectCurrentProjectPath()">选择当前目录</button></div><div class="directory-list">${directories||'<div class="muted">没有下级文件夹</div>'}</div>${data.truncated?'<div class="danger-note">文件夹过多，仅显示前 500 个。</div>':''}`;
  } catch(error) { browser.innerHTML=`<div class="empty">无法浏览：${esc(error.message)}</div>`; }
}
function selectCurrentProjectPath(){const value=$('#project-manual-path').value.trim();state.projectPicker.selectedPath=value;$('#project-selected-path').textContent=value||'尚未选择';toast('已选择当前目录');}
function closeProjectDialog(){const dialog=$('#project-dialog');if(dialog.open)dialog.close();state.projectPicker=null;}
function openStorageSettings(){closeProjectDialog();navigate('settings');}
async function submitProjectDialog() {
  const picker = state.projectPicker;
  if (!picker) return;
  const path = $('#project-manual-path').value.trim() || picker.selectedPath;
  if (!path) return toast('请选择或填写项目目录', true);
  try {
    if (picker.mode === 'create') {
      const nameInput = $('#project-name'), name = nameInput.value.trim();
      if (!name) { nameInput.focus(); return toast('请输入项目名称', true); }
      const project = await api('/projects',{method:'POST',body:JSON.stringify({name,path})});
      closeProjectDialog();
      openProject(project.id);
      toast('项目已创建，可以开始全量扫描');
    } else {
      await api(`/projects/${picker.projectId}/path`,{method:'PATCH',body:JSON.stringify({path})});
      closeProjectDialog();
      toast('项目路径已更新');
      render();
    }
  } catch (error) { toast(error.message, true); }
}
async function newProject() { return openProjectDialog('create'); }
async function renameProject() { const project=selectedProject(); if(!project)return toast('请先选择项目',true); const name=prompt('新项目名称',project.name); if(!name)return; try{await api(`/projects/${project.id}/name`,{method:'PATCH',body:JSON.stringify({name})});render();}catch(error){toast(error.message,true);} }
async function relocateProject() { return openProjectDialog('relocate'); }
let projectDeletePending = false;
async function deleteProject(){const project=selectedProject();if(!project)return toast('请先选择项目',true);if(projectDeletePending)return toast('项目删除正在处理中，请稍候');if(!confirm(`删除项目“${project.name}”及数据库关联？\n不会删除磁盘媒体文件。`))return;projectDeletePending=true;toast('正在清理项目数据库记录，媒体文件不会被删除…');try{await api(`/projects/${project.id}`,{method:'DELETE'});state.selectedProjectId=null;toast('项目记录已删除');render();}catch(error){toast(error.message,true);}finally{projectDeletePending=false;}}
async function scanProject(){const project=selectedProject();if(!project)return toast('请先选择项目',true);if(!confirm(`开始全量扫描“${project.name}”？`))return;try{await api(`/projects/${project.id}/scan`,{method:'POST'});toast('扫描已启动');render();}catch(error){toast(error.message,true);}}
async function projectTask(states){const project=selectedProject();if(!project)return null;const jobs=await api('/tasks?limit=200');return jobs.find(item=>(Number(item.project_id)===project.id||Number(item.target_project_id)===project.id)&&states.includes(item.status));}
async function pauseProject(){const project=selectedProject();if(!project)return;try{const job=await projectTask(['running','waiting_for_storage','retrying']);if(!job)throw Error('该项目当前没有可以暂停的运行任务');await api(`/tasks/jobs/${job.id}/pause`,{method:'POST'});toast(`任务 #${job.id} 已暂停`);render();}catch(error){toast(error.message,true);}}
async function cancelProject(){const project=selectedProject();if(!project)return;try{const job=await projectTask(['running','paused','waiting_for_storage','retrying','cancelling']);if(!job)throw Error('该项目任务已经结束，无需取消');if(!confirm(`取消任务 #${job.id}？已完成的特征不会丢失。`))return;await api(`/tasks/jobs/${job.id}/cancel`,{method:'POST'});toast(`任务 #${job.id} 正在安全取消`);render();}catch(error){toast(error.message,true);}}
async function resumeProject(){const project=selectedProject();if(!project)return;try{const job=await projectTask(['paused','waiting_for_storage','retrying']);if(!job)throw Error('该项目没有可恢复任务');await api(`/tasks/jobs/${job.id}/resume`,{method:'POST'});toast(`任务 #${job.id} 已恢复`);render();}catch(error){toast(error.message,true);}}
async function addProjectPaths(kind){return openProjectActionPicker('add',kind);}
async function recycleProjectPaths(kind){return openProjectActionPicker('recycle',kind);}
async function addExclusions(kind){return openProjectActionPicker('exclude',kind);}

function projectActionPickerTitle(action,kind){const object=kind==='folder'?'文件夹':'文件';return {add:`选择要登记到项目的${object}`,recycle:`选择要${deletionModeLabel()}的${object}`,exclude:`选择要排除扫描的${object}`}[action];}
function projectActionPickerFooter(){const picker=state.projectActionPicker,count=picker?picker.selected.size:0;return `<div class="dialog-actions"><span id="project-action-picker-count" class="pill">已选 ${count} 项</span><button onclick="closeProjectActionPicker()">取消</button><button class="primary" ${count?'':'disabled'} onclick="commitProjectActionPicker()">确认选择</button></div>`;}
async function openProjectActionPicker(action,kind){const project=selectedProject();if(!project)return toast('请先选择项目',true);state.projectActionPicker={action,kind,projectId:Number(project.id),projectRoot:project.path,selected:new Map(),visibleVersions:new Map(),browseId:0,submitting:false,sortBy:'name',sortOrder:'asc',currentPath:project.path};const dialog=$('#project-action-picker-dialog'),content=$('#project-action-picker-content');content.innerHTML=`<h2>${projectActionPickerTitle(action,kind)}</h2><div class="empty">正在读取项目目录…</div>`;dialog.showModal();await browseProjectActionPath(project.path);}
function projectActionPickerSortControls(picker){
  return `<div class="picker-sort">
    <label>排序依据<select onchange="changeProjectActionSort('sortBy',this.value)"><option value="name" ${picker.sortBy==='name'?'selected':''}>名称</option><option value="created" ${picker.sortBy==='created'?'selected':''}>创建时间</option><option value="modified" ${picker.sortBy==='modified'?'selected':''}>修改时间</option></select></label>
    <label>顺序<select onchange="changeProjectActionSort('sortOrder',this.value)"><option value="asc" ${picker.sortOrder==='asc'?'selected':''}>正序</option><option value="desc" ${picker.sortOrder==='desc'?'selected':''}>倒序</option></select></label>
  </div>`;
}
function projectActionEntryMeta(item,sizeText=''){
  return `<small class="picker-entry-meta"><span>创建：${localTime(item.created_at)}</span><span>修改：${localTime(item.modified_at)}</span>${sizeText?`<span>大小：${sizeText}</span>`:''}</small>`;
}
function changeProjectActionSort(field,value){
  const picker=state.projectActionPicker;
  if(!picker||picker.submitting)return;
  picker[field]=value;
  browseProjectActionPath(picker.currentPath);
}
async function browseProjectActionPath(path){
  const picker=state.projectActionPicker,content=$('#project-action-picker-content');
  if(!picker||!content||picker.submitting)return;
  const browseId=++picker.browseId;
  picker.currentPath=path;
  content.innerHTML=`<h2>${projectActionPickerTitle(picker.action,picker.kind)}</h2><div class="empty">正在读取项目目录…</div>`;
  try{
    const query=new URLSearchParams({path,sort_by:picker.sortBy,order:picker.sortOrder});
    const data=await api(`/projects/${picker.projectId}/browse?${query}`,{cache:'no-store'}),selected=picker.selected,isFolder=picker.kind==='folder';
    if(picker!==state.projectActionPicker||browseId!==picker.browseId)return;
    picker.visibleVersions=new Map([data,...data.directories,...(data.files||[])].map(item=>[item.path,item.deletion_version]));
    picker.currentPath=data.path;
    const parent=data.parent?`<button data-path="${esc(data.parent)}" onclick="browseProjectActionPath(this.dataset.path)">⬆ 返回上一级</button>`:'';
    const current=data.path!==data.root&&isFolder?`<label class="picker-current"><input type="checkbox" data-path="${esc(data.path)}" ${checked(selected.has(data.path))} onchange="toggleProjectActionPath(this.dataset.path,this.checked)"> 选择当前文件夹</label>`:'';
    const directories=data.directories.map(item=>`<div class="picker-entry"><div class="picker-entry-main"><label>${isFolder?`<input type="checkbox" data-path="${esc(item.path)}" ${checked(selected.has(item.path))} onchange="toggleProjectActionPath(this.dataset.path,this.checked)">`:''} 📁 ${esc(item.name)}</label>${projectActionEntryMeta(item)}</div><button class="small" data-path="${esc(item.path)}" onclick="browseProjectActionPath(this.dataset.path)">进入</button></div>`).join('');
    const files=isFolder?'':(data.files||[]).map(item=>`<div class="picker-entry picker-file"><div class="picker-entry-main"><label><input type="checkbox" data-path="${esc(item.path)}" ${checked(selected.has(item.path))} onchange="toggleProjectActionPath(this.dataset.path,this.checked)"> ${item.media_type==='video'?'🎬':'🖼️'} ${esc(item.name)}</label>${projectActionEntryMeta(item,size(item.size))}</div></div>`).join('');
    content.innerHTML=`<h2>${projectActionPickerTitle(picker.action,picker.kind)}</h2><p class="section-help">浏览范围已锁定在当前项目目录内，支持跨文件夹多选。</p><div class="path-full"><b>当前目录</b><br>${esc(data.path)}</div><div class="picker-navigation-row"><div class="toolbar picker-navigation">${parent}</div>${projectActionPickerSortControls(picker)}</div>${current}<div class="picker-columns"><div><h3>文件夹</h3><div class="picker-list">${directories||'<div class="muted">没有下级文件夹</div>'}</div></div>${isFolder?'':`<div><h3>媒体文件</h3><div class="picker-list">${files||'<div class="muted">当前目录没有受支持的媒体文件</div>'}</div></div>`}</div>${data.truncated?'<div class="danger-note">条目较多，仅显示按当前顺序排列后的前 500 个文件夹和前 500 个媒体文件。</div>':''}${projectActionPickerFooter()}`;
  }catch(error){
    if(picker!==state.projectActionPicker||browseId!==picker.browseId)return;
    toast(error.message,true);
    content.innerHTML=`<h2>${projectActionPickerTitle(picker.action,picker.kind)}</h2><div class="empty">无法浏览：${esc(error.message)}</div>${projectActionPickerFooter()}`;
  }
}
function toggleProjectActionPath(path, value) {
  const picker = state.projectActionPicker;
  if (!picker || picker.submitting) return;
  // Keep the version from the original selection, even when navigating back
  // to a directory whose contents have since changed.
  if (value) picker.selected.set(path, picker.visibleVersions.get(path));
  else picker.selected.delete(path);
  $('#project-action-picker-count').textContent = `已选 ${picker.selected.size} 项`;
  $('#project-action-picker-content .dialog-actions .primary').disabled = !picker.selected.size;
}

function setProjectActionPending(picker, pending) {
  picker.submitting = pending;
  const content = $('#project-action-picker-content');
  content.setAttribute('aria-busy', String(pending));
  content.querySelectorAll('button, input, select').forEach(el => { el.disabled = pending; });
  const submit = content.querySelector('.dialog-actions .primary');
  submit.textContent = pending ? (picker.action === 'recycle' ? '正在删除…' : '正在提交…') : '确认选择';
  submit.disabled = pending || !picker.selected.size;
}

async function commitProjectActionPicker() {
  const picker = state.projectActionPicker;
  if (!picker || picker.submitting) return;
  if (!picker.selected.size) return toast('请至少选择一项', true);
  const paths = [...picker.selected.keys()], projectId = picker.projectId;
  const preview = paths.slice(0,5).join('\n'), more = paths.length > 5 ? `\n……另有 ${paths.length-5} 项` : '';
  if (picker.action === 'add' && !confirm(`已选择 ${paths.length} 个文件或文件夹：\n${preview}${more}\n\n是否立即扫描、与当前项目查重并保存特征？\n选择“取消”将不会创建任务、写入数据。`)) return;
  if (picker.action === 'recycle') {
    if ([...picker.selected.values()].some(version => !version)) {
      return toast('缺少目标版本信息，请刷新页面并重新选择', true);
    }
    const scope = picker.kind === 'folder' ? '个文件夹及其中的所有内容' : '个文件';
    if (!confirm(deletionWarning(`将对 ${paths.length} ${scope}执行“${deletionModeLabel()}”，并清除对应的媒体库记录。\n\n${preview}${more}`))) return;
  }
  setProjectActionPending(picker, true);
  try {
    if (picker.action === 'add') {
      await api(`/projects/${projectId}/add-paths`, {method:'POST', body:JSON.stringify({paths})});
      toast('项目增量扫描与入库已启动');
    } else if (picker.action === 'recycle') {
      const result = await api(`/projects/${projectId}/recycle-paths`, {
        method:'POST', body:JSON.stringify({
          paths, confirm_permanent:deletionIsPermanent(), expected_versions:[...picker.selected.values()]
        })
      });
      toast(`已${deletionModeLabel()} ${result.moved_targets} 项，清理 ${result.deleted_media_records} 条媒体记录`);
    } else {
      const result = await api(`/projects/${projectId}/exclusions`, {method:'POST', body:JSON.stringify({paths,path_type:picker.kind})});
      toast(`已保存 ${result.added} 个排除项`);
    }
    picker.submitting = false;
    closeProjectActionPicker();
    render();
  } catch (error) {
    setProjectActionPending(picker, false);
    if (picker.action === 'recycle') {
      // A partial success or a dropped response must never be replayed blindly.
      picker.selected.clear();
      await browseProjectActionPath(picker.currentPath);
      render();
    }
    toast(error.message, true);
  }
}

function closeProjectActionPicker() {
  if (state.projectActionPicker?.submitting) return;
  const dialog = $('#project-action-picker-dialog');
  if (dialog.open) dialog.close();
  state.projectActionPicker = null;
  $('#project-action-picker-content').removeAttribute('aria-busy');
}

$('#project-action-picker-dialog').addEventListener('cancel', event => {
  if (state.projectActionPicker?.submitting) event.preventDefault();
});
async function removeExclusions(){const project=selectedProject(),checks=[...document.querySelectorAll('.exclusion-check:checked')],ids=checks.map(item=>Number(item.value));if(!project||!ids.length)return toast('请选择排除项',true);const paths=checks.map(item=>{const row=item.closest('.path-row');return row?row.textContent.trim():'';}).filter(Boolean),preview=paths.slice(0,5).join('\n'),more=paths.length>5?`\n……另有 ${paths.length-5} 项`:'';if(!confirm(`准备取消 ${ids.length} 个排除项：\n${preview}${more}\n\n是否立即重新扫描这些内容、与当前项目查重并入库？\n选择“取消”将保留原排除项。`))return;try{await api(`/projects/${project.id}/exclusions/remove-and-scan`,{method:'POST',body:JSON.stringify({ids})});toast('排除项取消及重新扫描任务已启动');render();}catch(error){toast(error.message,true);}}

function rememberServerSelection() {
  const picker = $('#inc-project');
  if (picker) state.serverDraft = {projectId:picker.value, start:$('#inc-start-path').value, paths:$('#inc-paths').value};
}

async function incremental() {
  const isLocal = localCheck.source === 'local';
  const [projects, batches, settingsData] = await Promise.all([
    api('/projects'), isLocal ? getUploadOptions() : api('/incremental/batches'), isLocal ? api('/settings') : null
  ]);
  rememberServerSelection();
  state.projects = projects;
  if (isLocal) {
    state.blurPreviews = !!settingsData.blur_previews;
    return `${sourceTabs()}<div id="upload-host">${localPanel()}</div>`;
  }
  state.newestBatchId = batches.reduce((id, batch) => Math.max(id, Number(batch.id)), 0);
  const pending = state.pendingBatch;
  if (pending) {
    // The server accepts a task before its worker creates the batch row.
    // Never attach the action to a previous job during this interval.
    const created = batches.find(batch => Number(batch.id) > pending.after && Number(batch.project_id) === pending.projectId);
    if (created) {
      state.selectedBatchId = Number(created.id);
      state.pendingBatch = null;
    } else if (Date.now() < pending.deadline) scheduleLiveRefresh();
  } else if (!batches.some(batch => Number(batch.id) === state.selectedBatchId)) {
    state.selectedBatchId = batches.length ? Number(batches[0].id) : null;
  }
  const previous = state.serverDraft.projectId || state.selectedProjectId;
  const {paths, start} = state.serverDraft;
  const waiting = state.pendingBatch && Date.now() < state.pendingBatch.deadline;
  return `${sourceTabs()}<div class="panel server-picker"><h2>选择服务器上的文件</h2>
    <p class="section-help">从增量查重根目录选择文件，与目标项目比对。结果按批次保存，不会把外部文件加入项目。</p>
    <div class="form-grid">
      <div class="field"><label for="inc-project">目标项目</label><select id="inc-project">
        ${projects.map(p=>`<option value="${p.id}" ${Number(p.id)===Number(previous) ? 'selected' : ''}>${esc(p.name)} · ${esc(p.path)}</option>`).join('') || '<option value="">请先创建项目</option>'}
      </select></div>
      <input type="hidden" id="inc-mode" value="compare">
      <div class="field"><label for="inc-start-path">起始目录（可选）</label>
        <div class="input-button-row"><input id="inc-start-path" value="${esc(start)}" placeholder="默认从增量查重目录开始">
          <button onclick="openIncrementalPicker()">${icon('folder')}浏览目录</button>
        </div>
      </div>
    </div>
    <div class="field"><label for="inc-paths">已选服务器路径（每行一个）</label>
    <textarea id="inc-paths" class="input-area incremental-path-input" placeholder="浏览目录或填写服务器路径">${esc(paths)}</textarea></div>
    <div class="toolbar"><button class="primary" onclick="startIncremental()" ${projects.length && !waiting && !state.startingBatch ? '' : 'disabled'}>${icon('scan')}开始查重</button><button onclick="clearIncrementalPaths()">清空路径</button>${!projects.length ? '<button onclick="newProject()">新建项目</button>' : ''}</div>
  </div>
  <div class="panel"><div class="panel-head"><h2>查重批次</h2>
    <button onclick="viewSelectedBatchDuplicates()" ${state.selectedBatchId ? '' : 'disabled'}>在重复组中查看 ${icon('next')}</button></div>
    ${state.pendingBatch ? `<p role="status" class="section-help">${waiting ? '正在创建本次查重批次…' : '尚未收到本次批次，请刷新页面或查看最近任务。'}</p>` : ''}
    <p class="section-help">这里只展示一次性外部增量查重任务。追加入库和取消排除后的结果可在项目中查看。</p>
    ${table(['批次','项目','状态','文件','重复','创建时间'],batches.map(batch=>`<tr data-batch-mode="${batch.mode}" data-project-id="${batch.project_id}" class="${Number(batch.id)===state.selectedBatchId?'selected-row':''}" onclick="selectBatch(${batch.id})">
      <td>#${batch.id}</td><td>${esc(batch.project_name)}</td><td>${statusPill(batch.status)}</td><td>${batch.total_count}</td><td>${batch.duplicate_count}</td><td>${localTime(batch.created_at)}</td></tr>`))}
  </div>`;
}
function clearIncrementalPaths(){const input=$('#inc-paths');if(input)input.value='';}
function incrementalPickerFooter(){const count=state.incrementalPicker?state.incrementalPicker.selected.size:0;return `<div class="dialog-actions"><span id="incremental-picker-count" class="pill">已选 ${count} 项</span><button onclick="closeIncrementalPicker()">取消</button><button class="primary" onclick="commitIncrementalPicker()">加入增量列表</button></div>`;}
async function openIncrementalPicker(){const dialog=$('#incremental-picker-dialog'),content=$('#incremental-picker-content'),start=($('#inc-start-path')&&$('#inc-start-path').value.trim())||'',mode=$('#inc-mode').value,scope=mode==='compare'?'incremental':'media';state.incrementalPicker={selected:new Set(),scope};content.innerHTML='<h2>选择增量文件或文件夹</h2><div class="empty">正在读取服务端目录…</div>';dialog.showModal();try{if(start){await browseIncrementalPath(start);return;}if(mode==='add'){const project=state.projects.find(item=>Number(item.id)===Number($('#inc-project').value));if(project){await browseIncrementalPath(project.path);return;}}const roots=await api(scope==='incremental'?'/storage/incremental-roots':'/storage/media-roots');const available=roots.filter(root=>root.exists&&root.readable),label=scope==='incremental'?'增量查重根目录':'媒体根目录';content.innerHTML=`<h2>选择增量文件或文件夹</h2><p class="section-help">选择后端可以访问的${label}开始浏览。需要其它位置时，请先在“设置”中添加对应根目录。</p><div class="directory-roots">${available.map(root=>`<button class="directory-button" data-path="${esc(root.path)}" onclick="browseIncrementalPath(this.dataset.path)"><b>${esc(root.name)}</b><br><small>${esc(root.path)}</small></button>`).join('')||`<div class="empty">没有可访问的${label}，请先前往设置配置。</div>`}</div>${incrementalPickerFooter()}`;}catch(error){toast(error.message,true);content.innerHTML=`<h2>选择增量文件或文件夹</h2><div class="empty">${esc(error.message)}</div>${incrementalPickerFooter()}`;}}
async function browseIncrementalPath(path){const content=$('#incremental-picker-content');if(!content||!state.incrementalPicker)return;content.innerHTML='<h2>选择增量文件或文件夹</h2><div class="empty">正在读取目录…</div>';try{const scope=state.incrementalPicker.scope,data=await api(`/storage/browse?scope=${scope}&path=${encodeURIComponent(path)}`),selected=state.incrementalPicker.selected;const parent=data.parent?`<button data-path="${esc(data.parent)}" onclick="browseIncrementalPath(this.dataset.path)">⬆ 返回上一级</button>`:'';const currentChecked=checked(selected.has(data.path));const directories=data.directories.map(item=>`<div class="picker-entry"><label><input type="checkbox" data-path="${esc(item.path)}" ${checked(selected.has(item.path))} onchange="toggleIncrementalPickerPath(this.dataset.path,this.checked)"> 📁 ${esc(item.name)}</label><button class="small" data-path="${esc(item.path)}" onclick="browseIncrementalPath(this.dataset.path)">进入</button></div>`).join('');const files=(data.files||[]).map(item=>`<label class="picker-entry picker-file"><span><input type="checkbox" data-path="${esc(item.path)}" ${checked(selected.has(item.path))} onchange="toggleIncrementalPickerPath(this.dataset.path,this.checked)"> ${item.media_type==='video'?'🎬':'🖼️'} ${esc(item.name)}</span><small>${size(item.size)}</small></label>`).join('');content.innerHTML=`<h2>选择增量文件或文件夹</h2><div class="path-full"><b>当前目录</b><br>${esc(data.path)}</div><div class="toolbar picker-navigation">${parent}</div><label class="picker-current"><input type="checkbox" data-path="${esc(data.path)}" ${currentChecked} onchange="toggleIncrementalPickerPath(this.dataset.path,this.checked)"> 选择当前整个文件夹（递归扫描）</label><div class="picker-columns"><div><h3>文件夹</h3><div class="picker-list">${directories||'<div class="muted">没有下级文件夹</div>'}</div></div><div><h3>媒体文件</h3><div class="picker-list">${files||'<div class="muted">当前目录没有受支持的媒体文件</div>'}</div></div></div>${data.truncated?'<div class="danger-note">条目较多，仅显示前 500 个文件夹和前 500 个媒体文件。</div>':''}${incrementalPickerFooter()}`;}catch(error){toast(error.message,true);content.innerHTML=`<h2>选择增量文件或文件夹</h2><div class="empty">无法浏览：${esc(error.message)}</div>${incrementalPickerFooter()}`;}}
function toggleIncrementalPickerPath(path,value){if(!state.incrementalPicker)return;value?state.incrementalPicker.selected.add(path):state.incrementalPicker.selected.delete(path);const count=$('#incremental-picker-count');if(count)count.textContent=`已选 ${state.incrementalPicker.selected.size} 项`;}
function commitIncrementalPicker(){if(!state.incrementalPicker||!state.incrementalPicker.selected.size)return toast('请至少选择一个文件或文件夹',true);const input=$('#inc-paths'),existing=input.value.split(/\r?\n/).map(item=>item.trim()).filter(Boolean),merged=[...new Set([...existing,...state.incrementalPicker.selected])],added=merged.length-existing.length;input.value=merged.join('\n');closeIncrementalPicker();toast(added?`已加入 ${added} 个路径`:'所选路径已经在增量列表中');}
function closeIncrementalPicker(){const dialog=$('#incremental-picker-dialog');if(dialog.open)dialog.close();state.incrementalPicker=null;}
async function startIncremental() {
  if (state.startingBatch) return;
  const id = $('#inc-project').value;
  const paths = $('#inc-paths').value.split(/\r?\n/).map(x => x.trim()).filter(Boolean);
  if (!id) return toast('请先选择目标项目', true);
  if (!paths.length) return toast('请输入至少一个路径', true);
  const after = state.newestBatchId;
  state.startingBatch = true;
  const button = $('.server-picker .primary');
  button.disabled = true;
  try {
    await api(`/projects/${id}/incremental`, {method:'POST',body:JSON.stringify({paths})});
    state.pendingBatch = {projectId:Number(id), after, deadline:Date.now()+15000};
    state.selectedBatchId = null;
    toast('服务器查重已启动');
  } catch (error) { toast(error.message,true); }
  finally {
    state.startingBatch = false;
    if (state.page === 'incremental' && localCheck.source === 'server') render({skipHealth:true});
  }
}
function selectBatch(id){state.pendingBatch=null;state.selectedBatchId=Number(id);state.selectedIncrementalMatch=null;render();}
async function viewSelectedBatchDuplicates(){if(!state.selectedBatchId)return toast('请先选择一个批次',true);const batches=await api('/incremental/batches'),batch=batches.find(item=>Number(item.id)===Number(state.selectedBatchId));if(!batch)return toast('批次不存在，请刷新后重试',true);state.duplicateScopeType=batch.mode==='compare'?'batch':'project';state.duplicateScopeId=batch.mode==='compare'?Number(batch.id):Number(batch.project_id);resetDuplicatePaging();navigate('duplicates');}
function selectIncrementalMatch(id,event){state.selectedIncrementalMatch=Number(id);document.querySelectorAll('tbody tr').forEach(row=>row.classList.remove('selected-row'));if(event&&event.currentTarget)event.currentTarget.classList.add('selected-row');}
async function incrementalReveal(projectSide){if(!state.selectedBatchId||!state.selectedIncrementalMatch)return toast('请先选择批次结果',true);const rows=await api(`/incremental/batches/${state.selectedBatchId}/matches`),row=rows.find(x=>Number(x.id)===state.selectedIncrementalMatch);if(!row)return;await revealOrCopyPath(projectSide?row.project_path:row.source_path);}
async function recycleIncrementalSource(){if(!state.selectedBatchId||!state.selectedIncrementalMatch)return toast('请先选择批次结果',true);if(!confirm(deletionWarning(`将所选外部文件${deletionModeLabel()}并清除媒体库数据。`)))return;try{await api(`/incremental/batches/${state.selectedBatchId}/matches/${state.selectedIncrementalMatch}/recycle-source`,{method:'POST',body:JSON.stringify({confirm_permanent:deletionIsPermanent()})});toast(`已${deletionModeLabel()}`);render();}catch(error){toast(error.message,true);}}

function duplicateRow(row) {
  return `<tr data-match-row-id="${row.id}" class="duplicate-match-row ${state.selectedDetail&&Number(state.selectedDetail.id)===Number(row.id)?'previewing-row':''}" ondblclick="showMatch(${row.id},true)" onclick="showMatch(${row.id})"><td class="check-cell" onclick="event.stopPropagation()"><input class="duplicate-check" data-match-id="${row.id}" type="checkbox" ${checked(state.selectedMatches.has(Number(row.id)))} onchange="toggleMatch(${row.id},this.checked,this)"></td><td>${localTime(row.updated_at)}</td><td><span class="pill">${mediaTypeLabel(row.media_type||row.left_type)}</span></td><td>${esc(levelName(row.similarity_level))}</td><td>${(row.similarity*100).toFixed(1)}%</td><td>${esc(matchTypeName(row.duplicate_type))}</td><td class="path-full">${nameAndParent(row.left_path)}</td><td class="path-full">${nameAndParent(row.right_path)}</td><td class="path-full">${esc(row.evidence)}</td></tr>`;
}

function duplicateMobileCard(row) {
  const selected=state.selectedDetail&&Number(state.selectedDetail.id)===Number(row.id);
  return `<article tabindex="0" onkeydown="if(event.target===this && event.key==='Enter')this.click()" data-match-row-id="${row.id}" class="duplicate-mobile-card duplicate-match-row ${selected?'previewing-row':''}" onclick="showMatch(${row.id})">
    <div class="duplicate-mobile-card-head"><label onclick="event.stopPropagation()"><input class="duplicate-check" data-match-id="${row.id}" type="checkbox" ${checked(state.selectedMatches.has(Number(row.id)))} onchange="toggleMatch(${row.id},this.checked,this)"> 选择</label><span class="pill">${mediaTypeLabel(row.media_type||row.left_type)}</span><strong>${(row.similarity*100).toFixed(1)}%</strong></div>
    <div class="duplicate-mobile-meta"><span>${esc(levelName(row.similarity_level))}</span><span>${esc(matchTypeName(row.duplicate_type))}</span><span>${localTime(row.updated_at)}</span></div>
    <div class="duplicate-mobile-path" title="${esc(row.left_path)}"><b>A</b>${nameAndParent(row.left_path)}</div>
    <div class="duplicate-mobile-path" title="${esc(row.right_path)}"><b>B</b>${nameAndParent(row.right_path)}</div>
  </article>`;
}

function duplicateMobileCardsHtml(rows=state.duplicateItems){return rows.map(duplicateMobileCard).join('')||'<div class="empty">当前范围暂无重复记录</div>';}

function mediaTypeLabel(value){return value==='video'?'视频':value==='image'?'图片':value==='mixed'?'混合':'未知';}

const DUPLICATE_ROW_HEIGHT=50,DUPLICATE_WINDOW_SIZE=180,DUPLICATE_OVERSCAN=30;
function duplicateVirtualRowsHtml(){const total=state.duplicateItems.length,start=Math.min(Math.max(0,state.duplicateWindowStart),Math.max(0,total-DUPLICATE_WINDOW_SIZE)),end=Math.min(total,start+DUPLICATE_WINDOW_SIZE),top=start*DUPLICATE_ROW_HEIGHT,bottom=(total-end)*DUPLICATE_ROW_HEIGHT,rows=state.duplicateItems.slice(start,end).map(duplicateRow).join('');return `${top?`<tr class="virtual-spacer"><td colspan="9" style="height:${top}px"></td></tr>`:''}${rows}${bottom?`<tr class="virtual-spacer"><td colspan="9" style="height:${bottom}px"></td></tr>`:''}`||'<tr><td colspan="9" class="empty">当前范围暂无重复记录</td></tr>';}

async function duplicates() {
  const [scopes,settingsData] = await Promise.all([api('/duplicate-scopes'),api('/settings')]);
  if(state.duplicateThreshold!==null&&Number(state.duplicateThreshold)!==Number(scopes.minimum_similarity))resetDuplicatePaging();
  state.duplicateThreshold=Number(scopes.minimum_similarity);
  state.duplicateScopes=scopes;
  state.blurPreviews=!!settingsData.blur_previews;
  if(state.renderedPage!=='duplicates')state.previewClear=!state.blurPreviews;
  const available=state.duplicateScopeType==='project'?scopes.projects:scopes.batches;
  if(!available.some(item=>Number(item.id)===Number(state.duplicateScopeId))){
    const preferred=available.find(item=>Number(item.total_count)>0)||available[0];
    state.duplicateScopeId=preferred?Number(preferred.id):null;
    resetDuplicatePaging(false);
  }
  const selectedScope=available.find(item=>Number(item.id)===Number(state.duplicateScopeId));
  if(state.duplicateMediaType==='all'&&state.duplicatePage&&selectedScope&&Number(state.duplicatePage.total_count)!==Number(selectedScope.total_count))resetDuplicatePaging(false);
  if(state.duplicateScopeId&&!state.duplicatePage)await loadDuplicatePage(false,false);
  const scopeOptions=available.map(item=>`<option value="${item.id}" ${Number(item.id)===Number(state.duplicateScopeId)?'selected':''}>${esc(state.duplicateScopeType==='project'?item.name:`#${item.id} · ${item.project_name} · ${localTime(item.created_at)}`)}（${Number(item.total_count).toLocaleString()} 条）</option>`).join('');
  const scopeBar=`<div class="duplicate-scope-bar"><div class="tabs"><button class="${state.duplicateScopeType==='project'?'active':''}" onclick="setDuplicateScopeType('project')">项目结果</button><button class="${state.duplicateScopeType==='batch'?'active':''}" onclick="setDuplicateScopeType('batch')">增量查重任务</button></div><div class="field duplicate-scope-select"><label>${state.duplicateScopeType==='project'?'项目':'增量任务'}</label><select onchange="setDuplicateScopeId(this.value)">${scopeOptions||'<option>暂无可选范围</option>'}</select></div><div class="field duplicate-media-filter"><label>媒体</label><select onchange="setDuplicateMediaType(this.value)"><option value="all" ${state.duplicateMediaType==='all'?'selected':''}>全部</option><option value="image" ${state.duplicateMediaType==='image'?'selected':''}>图片</option><option value="video" ${state.duplicateMediaType==='video'?'selected':''}>视频</option></select></div></div>`;
  const viewSwitch = `<div class="view-switch"><button class="${state.duplicateView==='raw'?'active':''}" onclick="setDuplicateView('raw')">列表</button><button class="${state.duplicateView==='grouped'?'active':''}" onclick="setDuplicateView('grouped')">按文件夹</button></div>`;
  let listing;
  const page=state.duplicatePage;
  const pageUnit=state.duplicateView==='grouped'?'个文件夹组':'条';
  const progress=page?`<div class="duplicate-load-status"><b>已加载 ${Number(page.loaded_count||0).toLocaleString()} / 共 ${Number(page.total_count||0).toLocaleString()} ${pageUnit}</b>${page.has_more?' · 向下滚动继续加载':''}${state.duplicateLoading?' · 正在加载…':''}${state.duplicateLoadError?` · <span class="danger-note">加载失败</span> <button class="small" onclick="loadDuplicatePage(true)">重试加载</button>`:''}</div>`:`<div class="duplicate-load-status"><b>${state.duplicateLoadError?'加载失败':state.duplicateView==='grouped'?'正在加载文件夹分组…':'正在加载重复条目…'}</b>${state.duplicateLoadError?` · <span class="danger-note">${esc(state.duplicateLoadError)}</span> <button class="small" onclick="loadDuplicatePage(false)">重试加载</button>`:''}</div>`;
  const pageState=page||{total_count:0,loaded_count:0,has_more:false};
  if (!selectedScope) listing = emptyState('layers', state.duplicateScopeType === 'project' ? '尚无项目结果' : '暂无增量任务',
    state.duplicateScopeType === 'project' ? '扫描项目后，重复记录会显示在这里。' : '在增量查重里选择服务器目录，完成比对后即可查看。');
  else if (state.duplicateView === 'raw') listing = `${progress}<div class="table-wrap duplicate-table duplicate-scroll" onscroll="handleDuplicateScroll(this)"><table><thead><tr>${['','扫描时间','媒体','等级','相似度','判定类型','文件 A','文件 B','判定依据'].map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${page?duplicateVirtualRowsHtml():'<tr><td colspan="9" class="empty">正在加载重复条目…</td></tr>'}</tbody></table><div class="scroll-sentinel">${!page?'正在加载…':pageState.has_more?'继续下拉加载':'已加载全部结果'}</div></div><div class="duplicate-mobile-list" onscroll="handleDuplicateMobileScroll(this)">${page?duplicateMobileCardsHtml():'<div class="empty">正在加载重复条目…</div>'}<div class="scroll-sentinel">${!page?'正在加载…':pageState.has_more?'继续下拉加载':'已加载全部结果'}</div></div>`;
  else listing = `${progress}<div class="duplicate-group-list duplicate-scroll" onscroll="handleDuplicateScroll(this)">${page?(state.duplicateGroups.map(duplicateGroupHtml).join('')||'<div class="empty">当前范围暂无重复记录</div>'):'<div class="empty">正在加载重复分组…</div>'}<div class="scroll-sentinel">${!page?'正在加载…':pageState.has_more?'继续下拉加载':'已加载全部分组'}</div></div>`;
  return `<div class="duplicates-workspace">
    <div class="panel duplicate-list-panel">${scopeBar}<div class="panel-head"><div><h2>重复判定</h2><small class="muted">相似度 ≥ ${Math.round(state.duplicateThreshold * 100)}% · 始终显示完全相同的文件</small></div>${viewSwitch}</div>${listing}</div>
    <div class="panel duplicate-inspector-panel"><div class="panel-head"><h2>预览与文件操作 <span id="selection-count" class="pill">${state.selectedMatches.size?`批量已选 ${state.selectedMatches.size} 条`:'批量未选择'}</span></h2><div class="toolbar"><button onclick="selectAllVisible()">全选已加载</button><button onclick="clearMatchSelection()">取消选择</button><button class="back-to-list" onclick="document.querySelector('.duplicate-list-panel').scrollIntoView()">返回列表</button></div></div>
      <div class="duplicate-inspector"><div id="duplicate-detail" class="duplicate-detail-scroll">${duplicateDetailHtml()}</div>
        <div class="duplicate-actions">
          <div class="action-section" data-needs="preview"><strong>预览与对比</strong><div class="toolbar"><button onclick="setPreviewClear(true)">清晰预览</button><button onclick="setPreviewClear(false)">模糊预览</button><button onclick="hidePreview()">隐藏预览</button><button onclick="showComparison()">图片/视频对比</button></div></div>
          <details class="action-section" data-needs="preview"><summary>打开与定位</summary><div class="toolbar"><button onclick="copySide('A')">复制路径 A</button><button onclick="copySide('B')">复制路径 B</button><button onclick="mediaAction('A','open')">打开文件 A</button><button onclick="mediaAction('B','open')">打开文件 B</button><button onclick="revealOrCopySide('A')">${locationActionLabel('文件 A ')}</button><button onclick="revealOrCopySide('B')">${locationActionLabel('文件 B ')}</button><button onclick="revealBothSides()">同时打开 A、B 所在文件夹</button></div></details>
          <details class="action-section"><summary>隔离与删除文件</summary><div class="toolbar"><button data-needs="preview" onclick="quarantineSide('A')">A 移入隔离区</button><button data-needs="preview" onclick="quarantineSide('B')">B 移入隔离区</button><button data-needs="either" class="danger" onclick="recycleSelected('A')">删除 A（${deletionModeLabel()}）</button><button data-needs="either" class="danger" onclick="recycleSelected('B')">删除 B（${deletionModeLabel()}）</button></div></details>
          <details class="action-section"><summary>判定记录</summary><div class="toolbar"><button data-needs="batch" onclick="ignoreSelected()">不是重复并忽略</button><button data-needs="batch" class="danger" onclick="deleteSelectedMatches()">清理选中记录</button><button data-needs="scope" class="danger action-wide" onclick="clearCurrentDuplicateScope()">清理当前范围</button></div></details>
          <p class="duplicate-action-note">${deletionIsPermanent()?'Linux 服务端删除为永久删除且无法恢复；':'Windows 服务端删除会进入系统回收站；'}删除后同步清库，但不会删除所在文件夹；清理判定记录不会删除媒体文件。</p>
        </div>
      </div>
    </div>
  </div>`;
}

function duplicateGroupHtml(group){
  const open=state.openDuplicateGroups.has(group.key),selected=state.selectedDuplicateGroups.has(group.key);
  return `<details class="group-card" data-group-key="${group.key}" ${open?'open':''} ontoggle="onDuplicateGroupToggle(this)"><summary><input class="group-check" type="checkbox" onclick="event.stopPropagation()" ${checked(selected)} onchange="toggleDuplicateGroup('${group.key}',this.checked,this)"><span class="folders"><b><span class="pill">${mediaTypeLabel(group.media_type)}</span> ${Number(group.count).toLocaleString()} 条重复记录 · 最高 ${(group.highest_similarity*100).toFixed(1)}%</b><br><small>${esc(group.left_folder)} ⇄ ${esc(group.right_folder)}</small></span><span>${localTime(group.newest_at)}</span></summary><div class="group-items">${open?duplicateGroupItemsHtml(group.key):''}</div></details>`;
}

function duplicateGroupItemsHtml(key){
  const page=state.duplicateGroupPages.get(key),error=state.duplicateGroupErrors.get(key);
  if(error)return `<div class="empty danger-note">加载失败：${esc(error)} <button class="small" onclick="loadDuplicateGroupItems('${key}',false,this.closest('.group-card'))">重试加载</button></div>`;
  if(!page)return '<div class="empty group-loading">正在加载组内条目…</div>';
  const items=page.items||[];
  const records=window.matchMedia('(max-width: 900px)').matches
    ?`<div class="duplicate-mobile-group-items">${duplicateMobileCardsHtml(items)}</div>`
    :table(['','扫描时间','媒体','等级','相似度','判定类型','文件 A','文件 B','判定依据'],items.map(duplicateRow),'compact-table group-detail-scroll');
  return `${records}<div class="group-load-more">已加载 ${page.loaded_count} / ${page.total_count}${page.has_more?` <button class="small" onclick="loadDuplicateGroupItems('${key}',true,this.closest('.group-card'))">继续加载</button>`:''}</div>`;
}

let previewRevision = 0;
function resetDuplicatePaging(clearSelection=true){previewRevision++;if(state.duplicateRequestController)state.duplicateRequestController.abort();state.duplicateGroupControllers.forEach(controller=>controller.abort());state.duplicateRequestController=null;state.duplicateRequestPromise=null;state.duplicateGroupControllers=new Map();state.duplicateGroupErrors=new Map();state.duplicateLoading=false;state.duplicateLoadError='';state.duplicateWindowStart=0;state.duplicateDesktopScrollTop=0;state.duplicateMobileScrollTop=0;state.duplicateItems=[];state.duplicateGroups=[];state.duplicatePage=null;state.duplicateGroupPages=new Map();state.openDuplicateGroups=new Set();state.selectedDuplicateGroups=new Set();if(clearSelection){state.selectedMatches.clear();state.selectedDetail=null;}}
function duplicateScopeQuery(){return `scope_type=${state.duplicateScopeType}&scope_id=${state.duplicateScopeId}&media_type=${state.duplicateMediaType}`;}
async function loadDuplicatePage(append=true,refresh=true){
  if(!state.duplicateScopeId)return;
  if(state.duplicateRequestPromise){await state.duplicateRequestPromise;return;}
  const scopeType=state.duplicateScopeType,scopeId=state.duplicateScopeId,mediaType=state.duplicateMediaType,view=state.duplicateView,controller=new AbortController();
  state.duplicateRequestController=controller;state.duplicateLoading=true;state.duplicateLoadError='';
  const request=(async()=>{try{const current=append?state.duplicatePage:null,base=view==='raw'?'/duplicate-results':'/duplicate-folder-groups',query=[duplicateScopeQuery(),'limit=100'];if(current&&current.snapshot)query.push(`snapshot=${encodeURIComponent(current.snapshot)}`);if(current&&current.next_cursor)query.push(`cursor=${encodeURIComponent(current.next_cursor)}`);if(current)query.push(`loaded_before=${Number(current.loaded_count||0)}`);const page=await api(`${base}?${query.join('&')}`,{signal:controller.signal});if(controller.signal.aborted||scopeType!==state.duplicateScopeType||Number(scopeId)!==Number(state.duplicateScopeId)||mediaType!==state.duplicateMediaType||view!==state.duplicateView)return;if(append){if(view==='raw')state.duplicateItems.push(...page.items);else state.duplicateGroups.push(...page.items);}else{if(view==='raw')state.duplicateItems=page.items;else state.duplicateGroups=page.items;}state.duplicatePage=page;}catch(error){if(error.name!=='AbortError'){state.duplicateLoadError=error.message;toast(`加载重复结果失败：${error.message}`,true);}}finally{if(state.duplicateRequestController===controller){state.duplicateRequestController=null;state.duplicateLoading=false;state.duplicateRequestPromise=null;}}})();
  state.duplicateRequestPromise=request;await request;
  if(refresh&&!controller.signal.aborted&&state.page==='duplicates')render({skipHealth:true});
}
function handleDuplicateScroll(element){state.duplicateDesktopScrollTop=element.scrollTop;if(state.duplicateView==='raw'){const next=Math.max(0,Math.floor(element.scrollTop/DUPLICATE_ROW_HEIGHT)-DUPLICATE_OVERSCAN);if(Math.abs(next-state.duplicateWindowStart)>10){state.duplicateWindowStart=next;const body=element.querySelector('tbody');if(body){body.innerHTML=duplicateVirtualRowsHtml();syncAllGroupCheckboxes();}}}if(element.scrollHeight-element.scrollTop-element.clientHeight<320&&state.duplicatePage&&state.duplicatePage.has_more)loadDuplicatePage(true);}
function handleDuplicateMobileScroll(element){state.duplicateMobileScrollTop=element.scrollTop;if(element.scrollHeight-element.scrollTop-element.clientHeight<240&&state.duplicatePage&&state.duplicatePage.has_more)loadDuplicatePage(true);}
function setDuplicateScopeType(type){if(type===state.duplicateScopeType)return;state.duplicateScopeType=type;state.duplicateScopeId=null;resetDuplicatePaging();render();}
function setDuplicateScopeId(value){state.duplicateScopeId=Number(value)||null;resetDuplicatePaging();render();}
function setDuplicateMediaType(value){if(value===state.duplicateMediaType)return;state.duplicateMediaType=value;resetDuplicatePaging();render();}
async function onDuplicateGroupToggle(details){const key=details.dataset.groupKey;if(details.open){state.openDuplicateGroups.add(key);if(!state.duplicateGroupPages.has(key))await loadDuplicateGroupItems(key,false,details);}else state.openDuplicateGroups.delete(key);}
function refreshDuplicateGroup(details,key){
  if(!details||!details.isConnected||details.dataset.groupKey!==key)return;
  const host=details.querySelector('.group-items');if(!host)return;
  host.innerHTML=duplicateGroupItemsHtml(key);enhanceResponsiveTables();syncGroupCheckbox(details);
}
async function loadDuplicateGroupItems(key,append=true,details=null){const prior=state.duplicateGroupControllers.get(key);if(prior)return;const scopeType=state.duplicateScopeType,scopeId=state.duplicateScopeId,mediaType=state.duplicateMediaType,controller=new AbortController(),existing=append?state.duplicateGroupPages.get(key):null,query=[duplicateScopeQuery(),'limit=100'];state.duplicateGroupControllers.set(key,controller);state.duplicateGroupErrors.delete(key);refreshDuplicateGroup(details,key);if(existing&&existing.snapshot)query.push(`snapshot=${encodeURIComponent(existing.snapshot)}`);if(existing&&existing.next_cursor)query.push(`cursor=${encodeURIComponent(existing.next_cursor)}`);if(existing)query.push(`loaded_before=${existing.loaded_count||0}`);try{const page=await api(`/duplicate-folder-groups/${encodeURIComponent(key)}/items?${query.join('&')}`,{signal:controller.signal});if(controller.signal.aborted||scopeType!==state.duplicateScopeType||Number(scopeId)!==Number(state.duplicateScopeId)||mediaType!==state.duplicateMediaType)return;page.items=existing?[...existing.items,...page.items]:page.items;state.duplicateGroupPages.set(key,page);refreshDuplicateGroup(details,key);}catch(error){if(error.name!=='AbortError'){state.duplicateGroupErrors.set(key,error.message);toast(`加载分组条目失败：${error.message}`,true);refreshDuplicateGroup(details,key);}}finally{if(state.duplicateGroupControllers.get(key)===controller)state.duplicateGroupControllers.delete(key);}}
async function toggleDuplicateGroup(key,value,input){try{const body={scope_type:state.duplicateScopeType,scope_id:state.duplicateScopeId,group_keys:[key],media_type:state.duplicateMediaType};if(value){const result=await api('/duplicate-folder-groups/resolve',{method:'POST',body:JSON.stringify(body)});result.ids.forEach(id=>state.selectedMatches.add(Number(id)));state.selectedDuplicateGroups.add(key);}else{const result=await api('/duplicate-folder-groups/resolve',{method:'POST',body:JSON.stringify(body)});result.ids.forEach(id=>state.selectedMatches.delete(Number(id)));state.selectedDuplicateGroups.delete(key);}updateSelectionLabel();}catch(error){if(input)input.checked=!value;toast(error.message,true);}}

function duplicateDetailHtml() {
  const detail=state.selectedDetail;
  if (!detail) return emptyState('layers','选择一对文件进行预览','可分别查看两个文件，或打开对比模式。');
  const media=(side)=>{const prefix=side==='A'?'left':'right',id=detail[`${prefix}_media_id`],type=detail[`${prefix}_type`];if(state.previewHidden)return '<div class="muted">预览已隐藏</div>';if(type==='video'&&state.previewClear)return `<video controls preload="metadata" onloadedmetadata="fitPreviewMedia(this)" src="/api/v1/media/${id}/content"></video>`;return `<img onload="fitPreviewMedia(this)" src="/api/v1/media/${id}/thumbnail?blurred=${!state.previewClear}&width=640&height=420" alt="文件 ${side} 预览">`;};
  const metric=[];if(detail.coverage_ratio!=null)metric.push(`覆盖率 ${(detail.coverage_ratio*100).toFixed(0)}%`);if(detail.time_scale_ratio!=null)metric.push(`时间缩放 ${Number(detail.time_scale_ratio).toFixed(3)}`);if(detail.average_frame_similarity!=null)metric.push(`平均帧相似度 ${(detail.average_frame_similarity*100).toFixed(0)}%`);if(detail.local_inlier_count!=null)metric.push(`RANSAC 内点 ${detail.local_inlier_count} / ${(detail.local_inlier_ratio*100).toFixed(0)}%`);if(detail.overlap_ratio!=null)metric.push(`重叠 ${(detail.overlap_ratio*100).toFixed(0)}%`);const recommended=detail.recommendation_media_id===detail.left_media_id?'A':detail.recommendation_media_id===detail.right_media_id?'B':'人工选择';metric.push((recommended === '人工选择' ? '' : `推荐保留 ${recommended} · `) + (detail.recommendation_reason || '两者接近，建议人工选择'));
  return `<div class="preview-grid"><div class="preview-card"><div class="preview-media">${media('A')}</div>${previewName('文件 A', detail.left_path)}</div><div class="preview-card"><div class="preview-media">${media('B')}</div>${previewName('文件 B', detail.right_path)}</div></div><div class="match-metrics"><b>${mediaTypeLabel(detail.media_type||detail.left_type)} · ${(detail.similarity*100).toFixed(1)}% · ${esc(levelName(detail.similarity_level))} · ${esc(matchTypeName(detail.duplicate_type))}</b><br>${esc(detail.evidence)}<br>${metric.map(esc).join('　|　')}</div>`;
}

function fitPreviewMedia(element){const box=element&&element.parentElement;if(!box)return;const sourceWidth=Number(element.naturalWidth||element.videoWidth||0),sourceHeight=Number(element.naturalHeight||element.videoHeight||0),availableWidth=box.clientWidth,availableHeight=box.clientHeight;if(!sourceWidth||!sourceHeight||!availableWidth||!availableHeight)return;const scale=Math.min(availableWidth/sourceWidth,availableHeight/sourceHeight),width=Math.max(1,Math.floor(sourceWidth*scale)),height=Math.max(1,Math.floor(sourceHeight*scale));element.style.setProperty('width',`${width}px`,'important');element.style.setProperty('height',`${height}px`,'important');element.style.setProperty('object-fit','contain','important');}
function fitAllPreviewMedia(){document.querySelectorAll('.duplicate-inspector .preview-media>img,.duplicate-inspector .preview-media>video').forEach(fitPreviewMedia);}
window.addEventListener('resize',()=>requestAnimationFrame(fitAllPreviewMedia));
window.matchMedia('(max-width: 900px)').addEventListener('change', () => {
  if (state.page === 'duplicates' && state.duplicateView === 'grouped') render({skipHealth:true});
});

function setDuplicateView(view){if(view===state.duplicateView)return;state.duplicateView=view;resetDuplicatePaging();render();}
function syncGroupCheckbox(group){if(!group)return;const parent=group.querySelector('.group-check'),children=[...group.querySelectorAll('.group-items .duplicate-check')];if(!parent||!children.length)return;const selected=children.filter(item=>item.checked).length;parent.checked=selected===children.length;parent.indeterminate=selected>0&&selected<children.length;}
function syncAllGroupCheckboxes(){document.querySelectorAll('.group-card').forEach(syncGroupCheckbox);}
function toggleMatch(id,value,input){value?state.selectedMatches.add(Number(id)):state.selectedMatches.delete(Number(id));if(input)syncGroupCheckbox(input.closest('.group-card'));updateSelectionLabel();}
function toggleGroup(ids,value,input){ids.forEach(id=>value?state.selectedMatches.add(Number(id)):state.selectedMatches.delete(Number(id)));const group=input&&input.closest('.group-card');if(group)group.querySelectorAll('.group-items .duplicate-check').forEach(item=>item.checked=value);if(input)input.indeterminate=false;updateSelectionLabel();}
function syncDuplicateTools() {
  const preview = !!state.selectedDetail, batch = state.selectedMatches.size > 0;
  const allowed = {preview, batch, either: preview || batch, scope: !!state.duplicateScopeId};
  document.querySelectorAll('.duplicate-actions button').forEach(button => {
    const need = button.closest('[data-needs]')?.dataset.needs;
    if (need) button.disabled = !allowed[need];
  });
}
function updateSelectionLabel() {
  const label = $('#selection-count');
  if (label) label.textContent = state.selectedMatches.size ? `批量已选 ${state.selectedMatches.size} 条` : '批量未选择';
  syncDuplicateTools();
}
function clearMatchSelection() {
  state.selectedMatches.clear();
  state.selectedDuplicateGroups.clear();
  render({skipHealth:true});
}
async function selectAllVisible(){const rows=state.duplicateView==='raw'?state.duplicateItems:[...state.duplicateGroupPages.values()].flatMap(page=>page.items||[]);rows.forEach(row=>state.selectedMatches.add(Number(row.id)));render();}
async function showMatch(id, clear) {
  const revision = ++previewRevision;
  try {
    const detail = await api(`/duplicates/${id}`);
    if (revision !== previewRevision || state.page !== 'duplicates') return;
    state.selectedDetail = detail;
    state.previewClear=clear===undefined?!state.blurPreviews:!!clear;
    state.previewHidden = false;
    document.querySelectorAll('.duplicate-match-row').forEach(row =>
      row.classList.toggle('previewing-row', Number(row.dataset.matchRowId) === Number(id)));
    const target = $('#duplicate-detail');
    if (!target) return;
    target.innerHTML = duplicateDetailHtml();
    syncDuplicateTools();
    requestAnimationFrame(fitAllPreviewMedia);
    if (window.matchMedia('(max-width: 900px)').matches)
      target.closest('.duplicate-inspector-panel').scrollIntoView({block:'start'});
  } catch (error) { toast(error.message,true); }
}
function setPreviewClear(value){if(!state.selectedDetail)return toast('请先选择具体条目',true);state.previewClear=value;state.previewHidden=false;$('#duplicate-detail').innerHTML=duplicateDetailHtml();}
function hidePreview(){state.previewHidden=true;if($('#duplicate-detail'))$('#duplicate-detail').innerHTML=duplicateDetailHtml();}
function detailSide(side){if(!state.selectedDetail)return null;const prefix=side==='A'?'left':'right';return {id:state.selectedDetail[`${prefix}_media_id`],path:state.selectedDetail[`${prefix}_path`],type:state.selectedDetail[`${prefix}_type`]};}
async function copySide(side){const item=detailSide(side);if(!item)return toast('请先选择具体条目',true);try{const clientPath=await mappedWindowsPath(item.path);await writeClipboard(clientPath);toast(`已复制文件 ${side} 的 Windows 访问路径`);}catch(error){toast(error.message,true);}}
async function revealOrCopySide(side){const item=detailSide(side);if(!item)return toast('请先选择具体条目',true);await revealOrCopyPath(item.path);}
async function revealBothSides(){const left=detailSide('A'),right=detailSide('B');if(!left||!right)return toast('请先选择具体重复条目',true);try{if(hasWindowsClientBridge()){const results=[];for(const item of [left,right])results.push(await window.pywebview.api.reveal_path(item.path));const failures=results.filter(result=>!result||!result.ok);if(failures.length)throw Error(failures.map(result=>result&&result.error?result.error:'Windows 客户端无法打开资源管理器').join('；'));toast('已同时在资源管理器中定位文件 A 和 B');return;}const paths=await Promise.all([mappedWindowsPath(left.path),mappedWindowsPath(right.path)]),folders=paths.map(windowsParentPath);await writeClipboard(`文件 A：${folders[0]}\n文件 B：${folders[1]}`);paths.forEach(path=>{const opened=window.open(windowsFolderFileUrl(path),'_blank');if(opened)try{opened.opener=null;}catch(_error){}});toast('已请求打开 A、B 所在文件夹；若被浏览器拦截，两个路径已复制');}catch(error){toast(error.message,true);}}
async function mediaAction(side,action){const item=detailSide(side);if(!item)return toast('请先选择具体条目',true);try{await api(`/media/${item.id}/${action}`,{method:'POST'});toast(action==='open'?'已请求打开文件':'已请求定位文件');}catch(error){toast(error.message,true);}}
function selectedMatchIds(){return [...state.selectedMatches];}
async function recycleSelected(side){
  const batchIds=selectedMatchIds(),isBatch=batchIds.length>0;
  const ids=isBatch?batchIds:(state.selectedDetail?[Number(state.selectedDetail.id)]:[]);
  if(!ids.length)return toast('请先点击一条记录进行预览，或勾选需要批量处理的记录',true);
  try{
    const summary=await api('/duplicates/recycle-preview',{method:'POST',body:JSON.stringify({match_ids:ids,side})});
    if(!summary.record_count||!summary.file_count)return toast('这些重复记录已经不存在，请刷新后重试',true);
    const modeText=isBatch
      ?`已勾选 ${batchIds.length} 条重复记录，去重后将处理其中 ${summary.file_count} 个文件 ${side}。`
      :`当前没有批量勾选，将只处理正在预览记录中的文件 ${side}（共 1 个文件）。`;
    if(!confirm(deletionWarning(`${modeText}\n确认${deletionModeLabel()}并清除相应媒体库数据；不会删除所在文件夹。`)))return;
    const result=await api('/duplicates/recycle',{method:'POST',body:JSON.stringify({match_ids:ids,side,confirm_permanent:deletionIsPermanent()})});
    toast(`成功 ${result.successful.length} 个，失败 ${result.failures.length} 个`,result.failures.length>0);
    if(isBatch)state.selectedMatches.clear();
    state.selectedDetail=null;
    render();
  }catch(error){toast(error.message,true);}
}
async function quarantineSide(side){if(!state.selectedDetail)return toast('请选择一条具体记录',true);if(!confirm(`将文件 ${side} 移入安全隔离区？可在隔离区恢复。`))return;try{await api('/duplicates/quarantine',{method:'POST',body:JSON.stringify({match_id:state.selectedDetail.id,side})});toast('文件已移入隔离区');state.selectedDetail=null;render();}catch(error){toast(error.message,true);}}
async function ignoreSelected(){const ids=selectedMatchIds();if(!ids.length)return toast('请选择重复记录',true);if(!confirm(`将 ${ids.length} 条记录标记为不是重复并永久忽略这些文件对？`))return;try{await api('/duplicates/ignore',{method:'POST',body:JSON.stringify({ids})});state.selectedMatches.clear();state.selectedDetail=null;render();}catch(error){toast(error.message,true);}}
async function deleteSelectedMatches(){const ids=selectedMatchIds();if(!ids.length)return toast('请选择重复记录',true);if(!confirm(`只清理 ${ids.length} 条数据库判定，不删除媒体文件？`))return;try{await api('/duplicates',{method:'DELETE',body:JSON.stringify({ids})});state.selectedMatches.clear();state.selectedDetail=null;render();}catch(error){toast(error.message,true);}}
async function clearAllMatches(){if(!confirm('清空全部重复判定记录？不会删除任何媒体文件。'))return;try{const result=await api('/duplicates/all',{method:'DELETE'});toast(`已清理 ${result.deleted} 条判定`);state.selectedMatches.clear();state.selectedDetail=null;render();}catch(error){toast(error.message,true);}}
async function clearCurrentDuplicateScope(){if(!state.duplicateScopeId)return toast('当前没有可清理的结果范围',true);const label=state.duplicateScopeType==='project'?'当前项目':'当前增量任务';if(!confirm(`清理${label}中的全部重复判定关联？不会删除媒体文件，也不会影响其它项目或任务。`))return;try{const result=await api('/duplicate-results',{method:'DELETE',body:JSON.stringify({scope_type:state.duplicateScopeType,scope_id:state.duplicateScopeId})});toast(`已解除 ${result.unlinked} 条关联，清理 ${result.deleted} 条无归属判定`);resetDuplicatePaging();render();}catch(error){toast(error.message,true);}}

function showComparison(){const d=state.selectedDetail;if(!d)return toast('请选择具体条目',true);const dialog=$('#compare-dialog'),content=$('#compare-content');if(d.left_type==='video'){const max=Math.max(Number(d.left_duration||0),Number(d.right_duration||0),1),start=Math.min(Number(d.left_start_ms||0),Number(d.right_start_ms||0))/max*100,end=Math.max(Number(d.left_end_ms||0),Number(d.right_end_ms||0))/max*100;content.innerHTML=`<h2>视频同步对比</h2><div class="video-compare"><div><video id="video-a" controls src="/api/v1/media/${d.left_media_id}/content"></video><p>${esc(d.left_path)}<br>${d.left_width}×${d.left_height} · ${duration(d.left_duration)} · ${Number(d.left_fps||0).toFixed(2)} fps · ${size(d.left_bitrate||0)}/s</p></div><div><video id="video-b" controls src="/api/v1/media/${d.right_media_id}/content"></video><p>${esc(d.right_path)}<br>${d.right_width}×${d.right_height} · ${duration(d.right_duration)} · ${Number(d.right_fps||0).toFixed(2)} fps · ${size(d.right_bitrate||0)}/s</p></div></div><div class="timeline"><i style="left:${start}%;width:${Math.max(2,end-start)}%"></i></div><div class="toolbar"><button onclick="syncVideos(false)">同步播放</button><button onclick="syncVideos(true)">跳到匹配区间并播放</button><button onclick="pauseVideos()">全部暂停</button></div>`;}else{content.innerHTML=`<h2>图片重叠滑块对比</h2><div class="overlay-box"><img src="/api/v1/media/${d.right_media_id}/content"><img class="top-image" id="overlay-top" src="/api/v1/media/${d.left_media_id}/content"></div><div class="compare-controls"><span>文件 A</span><input type="range" min="0" max="100" value="50" oninput="setOverlay(this.value)"><span>文件 B</span></div><div class="preview-grid"><div class="path-full">${esc(d.left_path)}</div><div class="path-full">${esc(d.right_path)}</div></div>`;}dialog.showModal();}
function closeComparison(){const dialog=$('#compare-dialog');pauseVideos();dialog.close();}
function setOverlay(value, selector = '#overlay-top') {
  const image = $(selector);
  if (!image) return;
  const position = Math.max(0, Math.min(100, Number(value)));
  image.style.clipPath = `inset(0 ${100-position}% 0 0)`;
  image.parentElement.style.setProperty('--divider', `${position}%`);
}

// The range input also handles the keyboard. Dragging the image itself
// moves that same control, so both modes share one comparison position.
function slideComparison(event) {
  const box = event.target.closest('.overlay-box');
  if (!box || !event.isPrimary) return;
  if (event.type === 'pointerdown') {
    if (event.button !== 0) return;
    box.setPointerCapture(event.pointerId);
  } else if (!box.hasPointerCapture(event.pointerId)) return;
  const range = box.nextElementSibling?.querySelector('input[type=range]');
  if (!range) return;
  const bounds = box.getBoundingClientRect();
  range.value = 100 * (event.clientX - bounds.left) / bounds.width;
  range.dispatchEvent(new Event('input', {bubbles:true}));
}

for (const dialog of [$('#compare-dialog'), $('#upload-preview')]) {
  dialog.addEventListener('pointerdown', slideComparison);
  dialog.addEventListener('pointermove', slideComparison);
}
async function playVideoPair(a, b, leftStart, rightStart, scale) {
  try {
    a.currentTime = Math.max(0, Number(leftStart) / 1000);
    b.currentTime = Math.max(0, Number(rightStart) / 1000);
    b.playbackRate = Number(scale) >= .5 && Number(scale) <= 2 ? Number(scale) : 1;
    await Promise.all([a.play(), b.play()]);
  } catch (error) {
    a.pause();
    b.pause();
    if (error.name !== 'AbortError') toast('浏览器无法同时播放，请分别预览两个视频', true);
  }
}

function syncVideos(matchOnly) {
  const a = $('#video-a'), b = $('#video-b'), detail = state.selectedDetail;
  if (!a || !b || !detail) return;
  const scale = Number(detail.time_scale_ratio || 1);
  const leftStart = matchOnly ? detail.left_start_ms || 0 : a.currentTime * 1000;
  const rightStart = matchOnly ? detail.right_start_ms || 0 : leftStart * scale;
  return playVideoPair(a, b, leftStart, rightStart, scale);
}
function pauseVideos(){['#video-a','#video-b'].forEach(selector=>{const video=$(selector);if(video)video.pause();});}

async function quarantine(){const items=await api('/quarantine'),audit=await api('/audit?limit=500');return `<div class="panel"><div class="panel-head"><h2>安全隔离区</h2><div class="toolbar"><button onclick="restoreQuarantine()">恢复所选文件</button><button onclick="render()">刷新</button></div></div><p class="section-help">文件保留原路径、隔离路径和操作时间；路径冲突时使用安全的新名称，不提供永久删除。</p>${table(['','原路径','隔离路径','状态','操作时间','说明'],items.map(item=>`<tr class="${state.selectedQuarantineId===Number(item.id)?'selected-row':''}" onclick="state.selectedQuarantineId=${item.id};render()"><td><input type="radio" ${state.selectedQuarantineId===Number(item.id)?'checked':''}></td><td class="path-full">${esc(item.original_path)}</td><td class="path-full">${esc(item.quarantine_path)}</td><td>${statusPill(item.status)}</td><td>${localTime(item.operation_at)}</td><td>${esc(item.note||'')}</td></tr>`))}</div><div class="panel"><h2>文件操作审计</h2>${table(['时间','操作','源路径','目标路径','结果'],audit.map(item=>`<tr><td>${localTime(item.created_at)}</td><td>${esc(item.action)}</td><td class="path-full">${esc(item.source_path)}</td><td class="path-full">${esc(item.destination_path||'')}</td><td>${item.success?statusPill('completed'):`<span class="pill bad">${esc(item.error_message||'失败')}</span>`}</td></tr>`),'audit-list')}</div>`;}
async function restoreQuarantine(){if(!state.selectedQuarantineId)return toast('请选择隔离文件',true);if(!confirm('恢复所选文件到原目录？同名冲突时会使用安全新名称。'))return;try{const result=await api(`/quarantine/${state.selectedQuarantineId}/restore`,{method:'POST'});toast(`已恢复到 ${result.restored_path}`);state.selectedQuarantineId=null;render();}catch(error){toast(error.message,true);}}

async function errors(){const category=($('#error-category')&&$('#error-category').value)||'',resolved=($('#error-status')&&$('#error-status').value)||'false',query=new URLSearchParams({resolved});if(category)query.set('category',category);const rows=await api(`/errors?${query}`),categories={scan:'扫描',task:'后台任务',file_operation:'文件操作',project:'项目管理',storage:'存储配置',system:'系统'};return `<div class="panel"><div class="panel-head"><div><h2>错误记录</h2><p class="section-help">扫描、任务与文件操作失败记录。展开一条记录可查看完整原因和堆栈。</p></div><div class="toolbar"><select id="error-category" onchange="render()"><option value="">全部分类</option>${Object.entries(categories).map(([value,label])=>`<option value="${value}" ${category===value?'selected':''}>${label}</option>`).join('')}</select><select id="error-status" onchange="render()"><option value="false" ${resolved==='false'?'selected':''}>未解决</option><option value="true" ${resolved==='true'?'selected':''}>已解决</option><option value="all" ${resolved==='all'?'selected':''}>全部</option></select><button onclick="revealError()">${locationActionLabel('文件')}</button><button onclick="retryErrorJob()">重试</button><button onclick="resolveSelectedError()">标记已解决</button><button class="danger" onclick="deleteSelectedError()">删除选中</button><button class="danger" onclick="clearErrors()">清理已解决</button></div></div>${table(['','分类','任务','操作 / 阶段','路径','原因','时间'],rows.map(item=>`<tr data-error-path="${esc(item.path||'')}" class="${state.selectedErrorId===Number(item.id)?'selected-row':''}" onclick="selectError(${item.id},event)"><td><input type="radio" ${state.selectedErrorId===Number(item.id)?'checked':''}></td><td>${esc(categories[item.category]||item.category)}</td><td>${item.scan_job_id||'—'}</td><td>${esc(item.operation||'—')}<br><small>${esc(item.stage||'—')}</small></td><td class="path-full">${esc(item.path||'—')}</td><td class="path-full"><details><summary>${esc(item.error_type)}：${esc(item.message)}</summary><pre>${esc(item.details||item.message)}</pre></details></td><td>${localTime(item.last_occurred_at||item.created_at)}</td></tr>`))}</div>`;}
function selectError(id,event){state.selectedErrorId=Number(id);if(event&&event.currentTarget)state.selectedErrorPath=event.currentTarget.dataset.errorPath||null;document.querySelectorAll('tbody tr').forEach(row=>row.classList.remove('selected-row'));if(event&&event.currentTarget)event.currentTarget.classList.add('selected-row');}
async function revealError(){if(!state.selectedErrorId||!state.selectedErrorPath)return toast('请选择错误记录',true);await revealOrCopyPath(state.selectedErrorPath);}
async function retryErrorJob(){if(!state.selectedErrorId)return toast('请选择错误记录',true);const rows=await api('/errors?resolved=false'),row=rows.find(item=>Number(item.id)===state.selectedErrorId);if(!row||row.category!=='scan'||!row.retryable||!row.scan_job_id)return toast('只有可重试的扫描错误可以重试',true);try{await api(`/tasks/jobs/${row.scan_job_id}/retry-errors`,{method:'POST'});toast('失败文件重试已启动');}catch(error){toast(error.message,true);}}
async function deleteSelectedError(){if(!state.selectedErrorId)return toast('请选择错误记录',true);await api(`/errors/${state.selectedErrorId}`,{method:'DELETE'});state.selectedErrorId=null;state.selectedErrorPath=null;render();}
async function resolveSelectedError(){if(!state.selectedErrorId)return toast('请选择错误记录',true);await api(`/errors/${state.selectedErrorId}/resolved?resolved=true`,{method:'PATCH'});state.selectedErrorId=null;state.selectedErrorPath=null;toast('错误已标记为解决');render();}
async function clearErrors(){if(!confirm('清理全部已解决记录？不会删除媒体文件。'))return;const result=await api('/errors',{method:'DELETE'});state.selectedErrorId=null;state.selectedErrorPath=null;toast(`已清理 ${result.deleted} 条已解决记录`);render();}

async function settings(){const [settings,mediaRoots,incrementalRoots]=await Promise.all([api('/settings'),api('/storage/media-roots'),api('/storage/incremental-roots')]);const rootRows=(roots,empty,scope)=>roots.map(root=>`<div class="path-row"><div class="panel-head"><b>${esc(root.path)}</b><button class="danger small" data-path="${esc(root.path)}" onclick="removeStorageRoot('${scope}',this.dataset.path)">移除</button></div><span class="root-status ${root.exists&&root.readable?'':'bad'}">${root.exists?(root.readable?'当前可以访问':'存在但不可读'):'不存在或当前不可访问'} · ${Number(root.latency_ms||0)} ms</span>${root.error?`<br><small class="bad">${esc(root.error)}</small>`:''}</div>`).join('')||`<div class="muted">${empty}</div>`,mappings=settings.windows_path_mappings||{},mappingRoots=[...mediaRoots.map(root=>({...root,kind:'项目媒体'})),...incrementalRoots.map(root=>({...root,kind:'增量查重'}))],mappingRows=mappingRoots.map(root=>`<div class="path-row field"><label>${root.kind} · 后端路径</label><b>${esc(root.path)}</b><label style="margin-top:10px">Windows 访问路径（盘符或 SMB）</label><input class="windows-path-mapping" data-server-root="${esc(root.path)}" value="${esc(mappings[root.path]||'')}" placeholder="例如 Z:\\ 或 \\\\192.168.1.20\\share"></div>`).join('')||'<div class="muted">请先配置媒体或增量查重根目录。</div>';return `<div class="panel"><div class="panel-head"><h2>媒体根目录</h2><button class="primary" onclick="saveSettings()">应用设置</button></div><div class="form-grid"><div class="field"><label>项目媒体根目录（每行一个）</label><textarea id="set-media-roots" class="input-area" placeholder="Windows：D:\\Media 或 \\\\server\\share\nLinux：/mnt/media\nDocker：/media">${esc((settings.media_browse_roots||[]).join('\n'))}</textarea><div class="path-list">${rootRows(mediaRoots,'尚未配置，无法浏览或新建扫描项目。','media')}</div></div><div class="field"><label>增量查重根目录（每行一个）</label><textarea id="set-incremental-roots" class="input-area" placeholder="Windows：D:\\Incoming\nLinux：/mnt/incoming\nDocker：/incoming">${esc((settings.incremental_browse_roots||[]).join('\n'))}</textarea><div class="path-list">${rootRows(incrementalRoots,'未配置服务器增量目录，仍可使用本地上传。','incremental')}</div></div></div><div class="media-root-note"><b>两类目录都必须是运行 MediaDedup 后端的机器能够访问的路径。</b><br>项目媒体根目录保存正式收藏，增量查重根目录用于浏览服务器上的外部文件。本地上传无需配置增量目录。Docker 默认分别使用 <code>/media</code> 和 <code>/incoming</code>。失效目录只会禁用自身，不会影响其它目录或已有项目。</div></div><div class="panel"><div class="panel-head"><h2>Windows 路径映射</h2><button class="primary" onclick="saveSettings()">应用设置</button></div><p class="section-help">为每个后端根目录填写 Windows 可访问的绝对盘符（如 <code>Z:\\</code>）或完整 UNC 路径。若使用盘符，每台 Windows 客户端都需映射相同盘符。留空表示不启用映射。</p><div class="form-grid">${mappingRows}</div></div>
    <div class="panel"><div class="panel-head"><h2>匹配、预览与性能</h2><button class="primary" onclick="saveSettings()">应用设置</button></div><div class="form-grid"><div class="field"><label>相似度显示阈值（0–100）</label><input id="set-threshold" type="number" min="0" max="100" value="${settings.display_similarity_threshold*100}"></div><div class="field"><label>检测同级目录文件</label><select id="set-same"><option value="true" ${settings.compare_same_directory_files?'selected':''}>是</option><option value="false" ${!settings.compare_same_directory_files?'selected':''}>否</option></select></div><div class="field"><label>默认缩略图预览</label><select id="set-blur"><option value="true" ${settings.blur_previews?'selected':''}>模糊显示（隐私保护）</option><option value="false" ${!settings.blur_previews?'selected':''}>清晰显示</option></select></div><div class="field"><label>图片并发</label><input id="set-image" type="number" value="${settings.image_workers}"></div><div class="field"><label>视频并发（最多 2）</label><input id="set-video" type="number" value="${settings.video_workers}"></div><div class="field"><label>缩略图缓存上限（MB）</label><input id="set-cache" type="number" value="${settings.thumbnail_max_size_mb}"></div><div class="field"><label>存储最长等待（秒）</label><input id="set-wait" type="number" value="${settings.storage_max_wait_seconds}"></div></div><div class="toolbar" style="margin-top:15px"><button onclick="clearCache()">一键清理缩略图缓存</button></div></div>
    <div class="panel"><h2>数据目录</h2><p class="path-row">当前：${esc(settings.data_root)}</p><div class="field"><label>迁移到后端本地绝对路径</label><input id="data-root" placeholder="例如 D:\\MediaDedupData"></div><div class="toolbar" style="margin-top:12px"><button onclick="validateRoot()">检查目录</button><button class="primary" onclick="migrateRoot()">安全迁移</button></div><p class="section-help">迁移会复制并校验数据库，再原子切换指针；旧数据保留，完成后需要重启后端。</p></div>
    <div class="panel danger-zone"><h2>危险操作</h2><p class="danger-note">清除数据库、项目、特征、结果、缩略图、日志和配置，但绝不删除媒体目录中的原文件；隔离区非空时会拒绝。</p><button class="danger" onclick="clearAllAppData()">清除所有应用数据</button></div>`;}
async function saveSettings(){try{const lines=id=>$(id).value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean),windowsMappings={};document.querySelectorAll('.windows-path-mapping').forEach(input=>{const value=input.value.trim();if(value)windowsMappings[input.dataset.serverRoot]=value;});const blurPreviews=$('#set-blur').value==='true';await api('/settings',{method:'PUT',body:JSON.stringify({media_browse_roots:lines('#set-media-roots'),incremental_browse_roots:lines('#set-incremental-roots'),windows_path_mappings:windowsMappings,display_similarity_threshold:Number($('#set-threshold').value)/100,compare_same_directory_files:$('#set-same').value==='true',blur_previews:blurPreviews,image_workers:Number($('#set-image').value),video_workers:Number($('#set-video').value),thumbnail_max_size_mb:Number($('#set-cache').value),storage_max_wait_seconds:Number($('#set-wait').value)})});state.blurPreviews=blurPreviews;toast('设置已保存；预览、目录与 Windows 路径映射已更新');render();}catch(error){toast(error.message,true);}}
async function removeStorageRoot(scope,path){if(!confirm(`移除根目录配置？\n${path}\n\n不会删除项目、数据库记录或磁盘文件。`))return;try{await api(`/storage/roots?scope=${encodeURIComponent(scope)}&path=${encodeURIComponent(path)}`,{method:'DELETE'});toast('根目录配置已移除');render();}catch(error){toast(error.message,true);}}
async function clearCache(){if(!confirm('清理全部按需缩略图缓存？原媒体不受影响。'))return;await api('/cache/clear',{method:'POST'});toast('缩略图缓存已清理');}
async function validateRoot(){try{const result=await api('/data-root/validate',{method:'POST',body:JSON.stringify({path:$('#data-root').value})});toast(result.valid?`目录可用，剩余 ${size(result.free_bytes)}`:result.errors.join('；'),!result.valid);}catch(error){toast(error.message,true);}}
async function migrateRoot(){if(!confirm('迁移期间不能有运行任务。旧目录会保留，完成后需重启后端。继续？'))return;try{const result=await api('/data-root/migrate',{method:'POST',body:JSON.stringify({path:$('#data-root').value})});toast(result.requires_restart?'迁移完成，请重启后端':'数据目录未变化');}catch(error){toast(error.message,true);}}
async function clearAllAppData(){const first=confirm('这会清除 MediaDedup 的数据库、项目、特征、结果、缩略图和日志。\n不会删除媒体原文件。是否继续？');if(!first)return;const text=prompt('再次确认：请输入 CLEAR ALL DATA');if(text!=='CLEAR ALL DATA')return toast('确认文本不匹配，已取消',true);try{await api('/app-data/clear',{method:'POST',body:JSON.stringify({confirmation:text})});alert('应用数据已清除，请关闭并重启后端。');}catch(error){toast(error.message,true);}}

function clientConnectionPanel(info){const current=info.server_url||location.origin,recent=(info.recent_servers||[]).map(url=>{const active=url===current;return `<div class="recent-server-row"><code>${esc(url)}</code>${active?'<span class="pill ok">当前</span>':''}<button class="small" data-url="${esc(url)}" onclick="testClientServer(this.dataset.url)">测试</button><button class="small primary" data-url="${esc(url)}" onclick="switchClientServer(this.dataset.url)" ${active?'disabled':''}>切换</button><button class="small danger" data-url="${esc(url)}" onclick="removeRecentServer(this.dataset.url)" ${active?'disabled':''}>删除</button></div>`;}).join('');return `<div id="client-connection-panel" class="panel server-switch-panel"><div class="panel-head"><div><h2>客户端连接</h2><small class="muted">当前连接：${esc(current)}</small></div>${info.embedded?'<span class="pill ok">Windows GUI</span>':'<span class="pill">Web 浏览器</span>'}</div>${info.embedded?`<div class="field"><label>服务器地址</label><div class="input-button-row"><input id="client-server-url" value="${esc(current)}" placeholder="例如 http://192.168.1.20:8765"><button onclick="testClientServer()">测试连接</button><button class="primary" onclick="switchClientServer()">切换连接</button></div></div><div class="recent-server-list">${recent||'<div class="muted">暂无其它最近服务器</div>'}</div>`:'<p class="section-help">浏览器当前连接由地址栏决定。如需切换服务器，请访问另一台后端的 URL。</p>'}</div>`;}
async function renderClientConnectionPanel() {
  if (state.page !== 'settings') return;
  const revision = state.renderRevision;
  const release = await api('/client/windows').catch(() => null);
  if (state.page !== 'settings' || revision !== state.renderRevision) return;
  let info = {embedded:false, server_url:location.origin, recent_servers:[]};
  if (window.pywebview?.api?.client_info) {
    try { info = await window.pywebview.api.client_info(); }
    catch (error) { toast(error.message, true); }
  }
  if (state.page !== 'settings' || revision !== state.renderRevision) return;
  const template = document.createElement('template');
  template.innerHTML = clientConnectionPanel(info) + windowsClientPanel(info, release);
  $('#client-connection-panel')?.remove();
  $('#windows-client-panel')?.remove();
  $('#content').prepend(template.content);
  const check = $('#check-windows-update');
  if (check) check.onclick = () => checkWindowsUpdate(release);
}

function windowsClientPanel(info, release) {
  const installed = info.embedded && info.client_version ? ` · 本机版本 ${esc(info.client_version)}` : '';
  const browserHint = info.embedded && !info.report_downloads
    ? '<p class="danger-note">当前客户端可能无法保存下载文件。请复制服务器地址，在浏览器中打开并下载。</p>' : '';
  const localHint = /^(localhost|127\.\d+\.\d+\.\d+|\[::1\])$/.test(location.hostname)
    ? '<p class="danger-note">当前地址仅指向本机。在其他电脑上使用时，请用服务器的局域网地址打开此页再下载配置。</p>' : '';
  // Only the local API supplies links. No GitHub request is needed to show this panel.
  const valid = typeof release?.release_url === 'string' && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/releases$/.test(release.release_url)
    && /^[\w.-]+\.zip$/.test(release.asset_name)
    && release.download_url === `${release.release_url}/latest/download/${release.asset_name}`
    && release.check_url === release.release_url.replace('github.com/', 'api.github.com/repos/') + '/latest';
  return `<section id="windows-client-panel" class="panel" aria-labelledby="windows-client-title" tabindex="-1">
    <div class="client-package">
      <div class="client-title">
        <span class="tile-icon">${icon('desktop')}</span>
        <div><h2 id="windows-client-title">Windows 客户端</h2><small>${esc(release?.architecture || 'x64')} 绿色版${installed}</small></div>
      </div>
      ${valid ? `<a id="windows-download" href="${esc(release.download_url)}" target="_blank" rel="noreferrer noopener">${icon('download')}从 GitHub 下载 ZIP</a>` : ''}
    </div>
    ${valid ? `<div class="client-release">
      <button class="text-button" id="check-windows-update">${icon('refresh')}检查最新版本</button>
      <a id="windows-releases" href="${esc(release.release_url)}" target="_blank" rel="noreferrer noopener">版本记录</a>
      <small id="windows-release-status" role="status">手动检查会连接 GitHub，浏览器可能发送当前站点地址。</small>
    </div>` : '<p class="danger-note">暂时无法获取下载链接，请刷新页面重试。</p>'}
    <div class="client-config">
      <div>
        <div class="client-address">
          <strong>自动连接</strong><code>${esc(location.origin)}</code>
          <button class="text-button" id="copy-server-url" onclick="copyServerUrl()">${icon('copy')}复制地址</button>
        </div>
        <small>解压 ZIP，将 client.toml 放在 MediaDedupClient.exe 同一目录，再启动客户端。</small>
      </div>
      <button id="download-client-config" onclick="downloadClientConfig()">${icon('download')}下载连接配置</button>
    </div>
    ${localHint}${browserHint}
  </section>`;
}

async function checkWindowsUpdate(release) {
  const button = $('#check-windows-update'), status = $('#windows-release-status');
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  button.disabled = true;
  status.textContent = '正在检查 GitHub 最新版本…';
  try {
    const response = await fetch(release.check_url, {
      credentials:'omit', referrerPolicy:'no-referrer', redirect:'error', cache:'no-store', signal:controller.signal
    });
    if (response.status === 404) {
      status.textContent = '暂未找到公开版本，请稍后再试。';
      return;
    }
    if (!response.ok) throw Error();
    const latest = await response.json();
    const tag = /^windows-v(\d+\.\d+\.\d+)$/.exec(latest.tag_name);
    const asset = latest.assets.find(item => item.name === release.asset_name && (!item.state || item.state === 'uploaded'));
    if (!tag || !asset) {
      status.textContent = '最新发布中没有 Windows 客户端 ZIP，请查看版本记录。';
      return;
    }
    const details = [`最新版本 ${tag[1]}`];
    if (Number.isSafeInteger(asset.size) && asset.size > 0) details.push(size(asset.size));
    const published = Date.parse(latest.published_at);
    if (Number.isFinite(published)) details.push(`${new Date(published).toLocaleDateString('zh-CN')} 发布`);
    status.textContent = details.join(' · ');
  } catch (_) {
    status.textContent = '暂时无法检查版本，仍可直接下载或查看版本记录。';
  } finally {
    clearTimeout(timer);
    button.disabled = false;
  }
}

async function copyServerUrl() {
  try { await writeClipboard(location.origin); toast('已复制服务器地址'); }
  catch (error) { toast(error.message, true); }
}

function downloadClientConfig() {
  const config = `[client]\nserver_url = ${JSON.stringify(location.origin)}\n`;
  const link = document.createElement('a');
  link.download = 'client.toml';
  link.href = URL.createObjectURL(new Blob([config], {type:'application/toml;charset=utf-8'}));
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
async function testClientServer(serverUrl){const input=$('#client-server-url'),value=serverUrl||(input?input.value.trim():'');if(!value)return toast('请输入服务器地址',true);const result=await window.pywebview.api.test_server(value);toast(result.ok?`连接成功，服务端版本 ${result.server_version||'未知'}`:result.error,!result.ok);}
async function switchClientServer(serverUrl){const input=$('#client-server-url'),value=serverUrl||(input?input.value.trim():'');if(!value)return toast('请输入服务器地址',true);if(!confirm(`切换到服务器 ${value}？\n当前页面会重新加载。`))return;const result=await window.pywebview.api.switch_server(value);if(!result.ok)return toast(result.error,true);location.replace(`${result.url}/?client_session=${Date.now()}`);}
async function removeRecentServer(value){const result=await window.pywebview.api.remove_server(value);if(!result.ok)return toast(result.error,true);renderClientConnectionPanel();}

function morphNode(current, next) {
  if (!current) return next.cloneNode(true);
  if (!next) { current.remove(); return null; }
  if (current.nodeType !== next.nodeType || (current.nodeType === 1 && current.tagName !== next.tagName)) {
    const replacement = next.cloneNode(true); current.replaceWith(replacement); return replacement;
  }
  if (current.nodeType === 3) {
    if (current.nodeValue !== next.nodeValue) current.nodeValue = next.nodeValue;
    return current;
  }
  const preservePreviewFit = current.nodeType === 1 && typeof current.matches === 'function' &&
    current.matches('.duplicate-inspector .preview-media>img,.duplicate-inspector .preview-media>video');
  [...current.attributes].forEach(attribute => {
    if (preservePreviewFit && attribute.name === 'style') return;
    if (current instanceof HTMLDetailsElement && attribute.name === 'open' && current.matches('.action-section,.file-location')) return;
    if (!next.hasAttribute(attribute.name)) current.removeAttribute(attribute.name);
  });
  [...next.attributes].forEach(attribute => {
    if (current.getAttribute(attribute.name) !== attribute.value) current.setAttribute(attribute.name, attribute.value);
  });
  if (current instanceof HTMLInputElement && document.activeElement !== current) {
    if (['checkbox','radio'].includes(current.type)) current.checked = next.checked;
    else current.value = next.value;
  } else if (current instanceof HTMLSelectElement && document.activeElement !== current) current.value = next.value;
  const currentChildren = [...current.childNodes], nextChildren = [...next.childNodes];
  const common = Math.min(currentChildren.length, nextChildren.length);
  for (let index=0; index<common; index++) morphNode(currentChildren[index], nextChildren[index]);
  for (let index=currentChildren.length-1; index>=nextChildren.length; index--) currentChildren[index].remove();
  for (let index=common; index<nextChildren.length; index++) current.appendChild(nextChildren[index].cloneNode(true));
  return current;
}

function updateContentSmoothly(html, replace = false) {
  const content = $('#content');
  if (replace || !content.childNodes.length) { content.innerHTML = html; return; }
  const template = document.createElement('template'); template.innerHTML = html;
  const currentChildren = [...content.childNodes], nextChildren = [...template.content.childNodes];
  const common = Math.min(currentChildren.length, nextChildren.length);
  for (let index=0; index<common; index++) morphNode(currentChildren[index], nextChildren[index]);
  for (let index=currentChildren.length-1; index>=nextChildren.length; index--) currentChildren[index].remove();
  for (let index=common; index<nextChildren.length; index++) content.appendChild(nextChildren[index].cloneNode(true));
}

async function render(options = {}) {
  const targetPage = state.page, revision = ++state.renderRevision;
  document.body.dataset.page = targetPage;
  const [title, subtitle] = pages[targetPage]; $('#title').textContent = title; $('#subtitle').textContent = subtitle;
  document.title = `${title} · MediaDedup`;
  const pageChanged = state.renderedPage !== targetPage;
  if (pageChanged) $('#content').innerHTML = '<div class="panel empty">正在读取…</div>';
  try {
    if (!options.skipHealth) {
      // A slow NAS probe must not block picking local media. Pages offering
      // destructive file actions need the server deletion policy first.
      if (targetPage === 'duplicates' || targetPage === 'projects') await checkHealth();
      else checkHealth();
    }
    const renderer = {dashboard,projects,incremental,duplicates,quarantine,errors,settings}[targetPage];
    const html = await renderer();
    if (revision !== state.renderRevision || targetPage !== state.page) return;
    updateContentSmoothly(html, pageChanged);
    enhanceResponsiveTables();
    if (targetPage === 'incremental' && uploadBusy()) updateUploadProgress();
    state.renderedPage = targetPage;
    if (targetPage === 'duplicates') {
      syncAllGroupCheckboxes();
      syncDuplicateTools();
      // morphNode intentionally removes attributes absent from the fresh HTML.
      // Re-apply the same measured fit used while resizing after every live
      // refresh, otherwise an already-loaded image can lose its inline size
      // without firing another load event.
      requestAnimationFrame(()=>{
        fitAllPreviewMedia();
        const desktop=document.querySelector('.duplicate-list-panel>.duplicate-scroll');
        const mobile=document.querySelector('.duplicate-mobile-list');
        if(desktop)desktop.scrollTop=Math.min(state.duplicateDesktopScrollTop,Math.max(0,desktop.scrollHeight-desktop.clientHeight));
        if(mobile)mobile.scrollTop=Math.min(state.duplicateMobileScrollTop,Math.max(0,mobile.scrollHeight-mobile.clientHeight));
      });
    }
    if (targetPage === 'settings') await renderClientConnectionPanel();
  } catch (error) {
    if (revision === state.renderRevision && targetPage === state.page)
      updateContentSmoothly(`<div class="panel empty">加载失败：${esc(error.message)}</div>`, pageChanged);
  }
}

window.addEventListener('pywebviewready', () => {
  if (state.page === 'settings' && $('#client-connection-panel')) renderClientConnectionPanel();
  if (['duplicates','incremental','errors'].includes(state.page)) render({background:true,skipHealth:true});
});
document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('close', () => {
  const element = $('#toast');
  if (element && element.closest('dialog') === dialog) document.body.appendChild(element);
}));
$('#compare-dialog').addEventListener('close', pauseVideos);
initWorkspace();

let liveRefreshTimer = null;
function scheduleLiveRefresh() {
  const serverBatches = state.page === 'incremental' && localCheck.source === 'server';
  if (!['dashboard','projects','duplicates'].includes(state.page) && !serverBatches) return;
  // Throttle rather than debounce: a busy scan can emit progress continuously,
  // so resetting the timer on every event would postpone updates indefinitely.
  if (liveRefreshTimer !== null) return;
  liveRefreshTimer = setTimeout(() => {
    liveRefreshTimer = null;
    if (['dashboard','projects','duplicates'].includes(state.page) ||
        (state.page === 'incremental' && localCheck.source === 'server')) {
      render({background:true,skipHealth:true});
    }
  }, 800);
}

// SSE is one-way and lighter than WebSocket for task progress. It avoids the
// former three-second full-page repaint; morphNode only changes DOM values that
// actually changed, preserving scroll position, previews and focused controls.
const taskEvents = new EventSource('/api/v1/events');
['started','progress','completed','stopped','paused','resumed','cancelling','cancelled'].forEach(
  type => taskEvents.addEventListener(type, scheduleLiveRefresh)
);

// Slow fallback covers server restarts and changes made by another client.
setInterval(() => {
  if (document.hidden) return;
  if (['dashboard','projects'].includes(state.page)) render({background:true});
  else checkHealth();
}, 15000);
