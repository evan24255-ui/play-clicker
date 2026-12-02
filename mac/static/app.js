let cfg = null;
let meta = null;
let mode = 'browse';
let dragStart = null;
let dragNow = null;
let flashTimer = null;
let calDragging = false;
let lastAngleSent = 0;
let lastTemplateReady = null;
let currentEvents = [];
let lastEventKey = '';

const $ = (id) => document.getElementById(id);
const canvas = $('overlay');
const ctx = canvas.getContext('2d');

const HINTS = {
  browse: '框选手机屏幕区域，再点选画面中央的白色播放图标。',
  roi: '在画面上按住拖动，框住手机屏幕区域。',
  icon: '点击画面中央那个白色圆环播放按钮（确保当前处于暂停状态）。',
  icon2: '点击画面左下角控制条上的三角形播放符号（暂停时才会出现）。'
};
const MODE_LABELS = {
  browse: '浏览模式', roi: '框选屏幕区域', icon: '点选播放图标', icon2: '点选左下角三角'
};

function flash(msg) {
  $('hint').textContent = msg;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => { $('hint').textContent = HINTS[mode]; }, 3500);
}

async function api(url, options) {
  const res = await fetch(url, options);
  let data;
  try { data = await res.json(); } catch (e) { data = { ok: false, error: '响应不是 JSON' }; }
  if (!res.ok && !data.error) data.error = 'HTTP ' + res.status;
  return data;
}

function post(url, body) {
  return api(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {})
  });
}

function setPath(obj, path, value) {
  const parts = path.split('.');
  let o = obj;
  while (parts.length > 1) o = o[parts.shift()];
  o[parts[0]] = value;
}

function setVal(id, value) {
  const el = $(id);
  if (!el || document.activeElement === el) return;
  if (el.type === 'checkbox') el.checked = !!value;
  else el.value = value;
}

const NUMBER_FIELDS = [
  ['det-interval', 'detection.interval_s'],
  ['det-threshold', 'detection.threshold'],
  ['det-confirm', 'detection.confirm_frames'],
  ['det-cooldown', 'detection.cooldown_s'],
  ['det-iconsize', 'detection.icon_size'],
  ['det-threshold2', 'detection.threshold2'],
  ['det-static', 'detection.static_diff'],
  ['srv-timeout', 'servo.timeout_s'],
  ['srv-idle', 'servo.idle_angle'],
  ['srv-press', 'servo.press_angle'],
  ['srv-hold', 'servo.hold_ms'],
  ['srv-amin', 'servo.angle_min'],
  ['srv-amax', 'servo.angle_max'],
  ['srv-pmin', 'servo.pulse_min_us'],
  ['srv-pmax', 'servo.pulse_max_us'],
  ['cam-width', 'camera.width'],
  ['cam-height', 'camera.height'],
  ['cam-fps', 'camera.fps']
];
const CHECK_FIELDS = [
  ['det-auto', 'detection.auto'],
  ['det-multiscale', 'detection.multiscale'],
  ['det-motion', 'detection.motion_fallback'],
  ['det-second', 'detection.use_second'],
  ['srv-detached', 'servo.start_detached']
];
const TEXT_FIELDS = [
  ['srv-url', 'servo.base_url'],
  ['srv-token', 'servo.token'],
  ['cam-source', 'camera.source']
];

function bindConfigFields() {
  const handler = (el, path, read) => async () => {
    if (!cfg) return;
    setPath(cfg, path, read(el));
    await post('/api/config', cfg);
    await loadState();
  };
  NUMBER_FIELDS.forEach(([id, path]) => {
    $(id).addEventListener('change', handler($(id), path, (el) => Number(el.value)));
  });
  CHECK_FIELDS.forEach(([id, path]) => {
    $(id).addEventListener('change', handler($(id), path, (el) => el.checked));
  });
  TEXT_FIELDS.forEach(([id, path]) => {
    $(id).addEventListener('change', handler($(id), path, (el) => el.value.trim()));
  });
}

function setBadge(id, text, state) {
  const el = $(id);
  el.textContent = text;
  el.classList.toggle('on', state === true);
  el.classList.toggle('off', state === false);
}

/* ---------- 匹配方式：圆环判据 / 模板匹配 ---------- */
function syncMatchRows() {
  const useTpl = $('det-use-template').checked;
  $('matchmode-row').style.display = useTpl ? 'flex' : 'none';
  $('mode-hint').textContent = useTpl
    ? '模板匹配：拿采样下来的图标小块做比对，适合图标形状特殊的场景。'
    : '圆环判据：只按圆周亮度对比判断，不依赖模板图，换主题也不用重新采样。';
}

async function applyMatchMode() {
  const useTpl = $('det-use-template').checked;
  const mode = useTpl ? ($('det-matchmode').value || 'gray') : 'ring';
  setPath(cfg, 'detection.match_mode', mode);
  await post('/api/config', cfg);
  await loadState();
  flash(useTpl ? '已切换到模板匹配' : '已切换到白色圆环判据');
}

/* ---------- 最近触发截图 ---------- */
function renderEvents(list) {
  currentEvents = list || [];
  const key = currentEvents.map((e) => e.id).join(',');
  if (key === lastEventKey) return;
  lastEventKey = key;
  const strip = $('event-strip');
  $('events-count').textContent = currentEvents.length + ' 条';
  if (!currentEvents.length) {
    strip.innerHTML = '<p class="muted">还没有触发记录，自动或手动点击后会在这里留下截图。</p>';
    return;
  }
  strip.innerHTML = currentEvents.map((e) => {
    const score = e.score == null ? '' : ' · ' + Number(e.score).toFixed(3);
    const kind = e.kind === 'auto' ? '自动' : '手动';
    return '<figure class="event-thumb" data-id="' + e.id + '" title="点击放大">' +
      '<img src="/api/events/' + e.id + '.jpg" alt="触发截图" loading="lazy">' +
      '<figcaption>' + escapeHtml(e.time) + ' · ' + kind + score + '</figcaption></figure>';
  }).join('');
}

function openLightbox(id, meta) {
  const e = meta || {};
  const kind = e.kind === 'auto' ? '自动触发' : '手动触发';
  const score = e.score == null ? '' : ' · 匹配度 ' + Number(e.score).toFixed(3);
  $('lightbox-img').src = '/api/events/' + id + '.jpg';
  $('lightbox-cap').textContent = (e.time || '') + ' · ' + kind + score;
  $('lightbox').hidden = false;
}

function closeLightbox() {
  $('lightbox').hidden = true;
  $('lightbox-img').removeAttribute('src');
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function frameSize() {
  // 用摄像头实际帧尺寸，而不是配置尺寸；两者不一致会导致框选变形、坐标错位
  const cam = meta && meta.camera;
  return {
    w: (cam && cam.width) || (cfg && cfg.camera.width) || 640,
    h: (cam && cam.height) || (cfg && cfg.camera.height) || 480
  };
}

function drawOverlay() {
  if (!cfg) return;
  const size = frameSize();
  const w = size.w;
  const h = size.h;
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  ctx.clearRect(0, 0, w, h);
  const roi = cfg.roi;
  if (roi) {
    ctx.fillStyle = 'rgba(34,197,94,0.10)';
    ctx.fillRect(roi.x, roi.y, roi.w, roi.h);
    ctx.strokeStyle = '#22c55e';
    ctx.lineWidth = Math.max(2, w / 320);
    ctx.setLineDash([]);
    ctx.strokeRect(roi.x, roi.y, roi.w, roi.h);
  }
  if (dragStart && dragNow) {
    const x = Math.min(dragStart.x, dragNow.x);
    const y = Math.min(dragStart.y, dragNow.y);
    const rw = Math.abs(dragNow.x - dragStart.x);
    const rh = Math.abs(dragNow.y - dragStart.y);
    ctx.strokeStyle = '#facc15';
    ctx.lineWidth = Math.max(2, w / 320);
    ctx.setLineDash([8, 5]);
    ctx.strokeRect(x, y, rw, rh);
    ctx.setLineDash([]);
  }
  const icon = cfg.icon_center;
  if (icon) {
    const s = icon.size || 96;
    const x = icon.x - s / 2;
    const y = icon.y - s / 2;
    ctx.strokeStyle = '#ef4444';
    ctx.lineWidth = Math.max(2, w / 320);
    ctx.strokeRect(x, y, s, s);
    ctx.beginPath();
    ctx.moveTo(icon.x - 10, icon.y); ctx.lineTo(icon.x + 10, icon.y);
    ctx.moveTo(icon.x, icon.y - 10); ctx.lineTo(icon.x, icon.y + 10);
    ctx.stroke();
  }
  // 第二图标位（左下角三角）用蓝色区分，尺寸小得多
  const icon2 = cfg.icon_center2;
  if (icon2) {
    const s2 = icon2.size || 28;
    const x2 = icon2.x - s2 / 2;
    const y2 = icon2.y - s2 / 2;
    ctx.strokeStyle = '#38bdf8';
    ctx.lineWidth = Math.max(2, w / 320);
    ctx.strokeRect(x2, y2, s2, s2);
    ctx.beginPath();
    ctx.moveTo(icon2.x - 7, icon2.y); ctx.lineTo(icon2.x + 7, icon2.y);
    ctx.moveTo(icon2.x, icon2.y - 7); ctx.lineTo(icon2.x, icon2.y + 7);
    ctx.stroke();
  }
}

function toSource(e) {
  const r = canvas.getBoundingClientRect();
  const size = frameSize();
  return {
    x: Math.round((e.clientX - r.left) / r.width * size.w),
    y: Math.round((e.clientY - r.top) / r.height * size.h)
  };
}

function bindCanvas() {
  canvas.addEventListener('pointerdown', async (e) => {
    if (!cfg) return;
    const p = toSource(e);
    if (mode === 'roi') {
      dragStart = p;
      dragNow = p;
      canvas.setPointerCapture(e.pointerId);
      drawOverlay();
    } else if (mode === 'icon') {
      const r = await post('/api/calibrate/icon', {
        x: p.x, y: p.y, size: cfg.detection.icon_size
      });
      flash(r.ok ? '已采样播放图标模板' : (r.error || '采样失败'));
      if (r.ok) lastTemplateReady = false;
      await loadState();
    } else if (mode === 'icon2') {
      const r = await post('/api/calibrate/icon2', {
        x: p.x, y: p.y, size: cfg.detection.icon2_size || 28
      });
      flash(r.ok ? '已采样左下角三角模板' : (r.error || '采样失败'));
      await loadState();
    }
  });
  canvas.addEventListener('pointermove', (e) => {
    if (!dragStart) return;
    dragNow = toSource(e);
    drawOverlay();
  });
  const finish = async (e) => {
    if (!dragStart) return;
    const p = toSource(e);
    const x = Math.min(dragStart.x, p.x);
    const y = Math.min(dragStart.y, p.y);
    const w = Math.abs(dragNow.x - dragStart.x);
    const h = Math.abs(dragNow.y - dragStart.y);
    dragStart = null;
    dragNow = null;
    if (w > 8 && h > 8) {
      const r = await post('/api/calibrate/roi', { x, y, w, h });
      flash(r.ok ? '屏幕区域已更新' : (r.error || '设置失败'));
    }
    await loadState();
  };
  canvas.addEventListener('pointerup', finish);
  canvas.addEventListener('pointercancel', finish);
}

function renderExposure(cam) {
  const stats = cam && cam.stats;
  $('exp-brightness').textContent = stats ? stats.brightness : '--';
  const clipEl = $('exp-clip');
  if (stats) {
    clipEl.textContent = stats.clip + '%';
    // 截断超过 15% 就是真的过曝了，软件调色补不回来，只能改曝光或环境光
    clipEl.style.color = stats.clip >= 15 ? '#a4231f' : (stats.clip >= 5 ? '#8a5a00' : '');
  } else {
    clipEl.textContent = '--';
    clipEl.style.color = '';
  }
  const info = $('exp-info');
  const e = cam && cam.exposure;
  if (!e || e.ok === false) {
    info.textContent = (e && e.error) ? e.error : (cam && cam.avctl_ready === false
      ? '未安装 PyObjC，无法控制曝光' : '未读取到曝光信息');
    return;
  }
  const dur = e.duration_s == null ? '--' : (e.duration_s * 1000).toFixed(1) + ' ms';
  info.textContent = [e.name, e.mode_label,
    '快门 ' + dur,
    'ISO ' + (e.iso == null ? '--' : e.iso),
    '补偿 ' + e.bias + ' EV'].join(' · ');
}

async function loadState() {
  const s = await api('/api/state');
  if (!s.config) return;
  cfg = s.config;
  meta = s;
  setVal('det-auto', cfg.detection.auto);
  setVal('det-interval', cfg.detection.interval_s);
  setVal('det-threshold', cfg.detection.threshold);
  setVal('det-confirm', cfg.detection.confirm_frames || 2);
  setVal('det-cooldown', cfg.detection.cooldown_s);
  setVal('det-multiscale', cfg.detection.multiscale);
  setVal('det-use-template', !!s.use_template);
  setVal('det-matchmode', cfg.detection.match_mode === 'ring' ? 'gray' : (cfg.detection.match_mode || 'gray'));
  syncMatchRows();
  setVal('det-iconsize', cfg.detection.icon_size);
  setVal('det-second', !!cfg.detection.use_second);
  setVal('det-threshold2', cfg.detection.threshold2 == null ? 0.55 : cfg.detection.threshold2);
  setVal('det-motion', !!cfg.detection.motion_fallback);
  setVal('det-static', cfg.detection.static_diff == null ? 1.5 : cfg.detection.static_diff);
  setVal('srv-url', cfg.servo.base_url);
  setVal('srv-token', cfg.servo.token);
  setVal('srv-timeout', cfg.servo.timeout_s);
  setVal('srv-idle', cfg.servo.idle_angle);
  setVal('srv-press', cfg.servo.press_angle);
  setVal('srv-hold', cfg.servo.hold_ms);
  setVal('srv-amin', cfg.servo.angle_min);
  setVal('srv-amax', cfg.servo.angle_max);
  setVal('srv-pmin', cfg.servo.pulse_min_us);
  setVal('srv-pmax', cfg.servo.pulse_max_us);
  setVal('srv-detached', cfg.servo.start_detached !== false);
  setVal('cam-source', cfg.camera.source);
  setVal('cam-width', cfg.camera.width);
  setVal('cam-height', cfg.camera.height);
  setVal('cam-fps', cfg.camera.fps);
  const exp = cfg.camera.exposure || {};
  setVal('exp-mode', exp.mode || 'auto');
  setVal('exp-bias', exp.bias == null ? '' : exp.bias);
  setVal('exp-duration', exp.duration_ms == null ? '' : exp.duration_ms);
  setVal('exp-iso', exp.iso == null ? '' : exp.iso);
  renderExposure(s.camera);

  const slider = $('cal-slider');
  slider.min = cfg.servo.angle_min;
  slider.max = cfg.servo.angle_max;
  $('cal-angle').textContent = s.servo.angle == null ? '--°' : Number(s.servo.angle).toFixed(1) + '°';
  $('cal-pulse').textContent = s.servo.pulse ? s.servo.pulse + 'µs' : '--';
  if (!calDragging && document.activeElement !== slider) {
    slider.value = s.servo.angle == null ? cfg.servo.idle_angle : s.servo.angle;
  }
  $('cal-sweep').disabled = !!s.servo.sweeping;
  $('cal-stop').disabled = !s.servo.sweeping;

  setBadge('badge-camera', s.camera.backend ? '摄像头 ' + s.camera.backend : '摄像头异常', !!s.camera.backend);
  setBadge('badge-servo', s.servo.connected ? '执行端在线' : '执行端离线', s.servo.connected);
  const modeName = s.use_template ? '模板匹配' : '圆环判据';
  setBadge('badge-template', s.detection_ready ? modeName + '就绪' : modeName + '未就绪', s.detection_ready);
  setBadge('badge-auto', cfg.detection.auto ? '自动检测中' : '自动检测关闭', cfg.detection.auto);

  $('score').textContent = s.last_score == null ? '--' : Number(s.last_score).toFixed(3);
  $('score2').textContent = s.last_score2 == null ? '--' : Number(s.last_score2).toFixed(3);
  const diffEl = $('diff');
  if (s.last_diff == null) {
    diffEl.textContent = '--';
    diffEl.style.color = '';
  } else {
    diffEl.textContent = Number(s.last_diff).toFixed(1) + (s.motion_static ? ' 静止' : '');
    diffEl.style.color = s.motion_static ? '#176c43' : '#1c2430';
  }
  $('streak').textContent = (s.hit_streak || 0) + ' / ' + (cfg.detection.confirm_frames || 2);
  const tplParts = [cfg.icon_center ? '中央 ' + cfg.icon_center.size + 'px' : '中央未标定'];
  if (cfg.detection.use_second) {
    tplParts.push(cfg.icon_center2 ? '左下角 ' + cfg.icon_center2.size + 'px' : '左下角未标定');
  }
  $('tpl-info').textContent = tplParts.join(' · ') +
    (s.template_ready && s.use_template ? ' · 模板已存' : '');
  $('template-img').style.visibility = s.template_ready ? 'visible' : 'hidden';
  // 只在模板状态从无到有时刷新一次，避免每轮轮询都重新下载 PNG
  if (s.template_ready && !lastTemplateReady) {
    $('template-img').src = '/api/template?t=' + Date.now();
  }
  lastTemplateReady = s.template_ready;

  $('logs').innerHTML = (s.logs || []).map((l) =>
    '<li class="' + escapeHtml(l.kind) + '"><span class="time">' + escapeHtml(l.time) +
    '</span><span class="msg">' + escapeHtml(l.msg) + '</span></li>'
  ).join('');
  renderEvents(s.events);
  drawOverlay();
}

function bindButtons() {
  document.querySelectorAll('[data-mode]').forEach((btn) => {
    btn.addEventListener('click', () => {
      mode = btn.dataset.mode;
      document.querySelectorAll('[data-mode]').forEach((b) => b.classList.toggle('active', b === btn));
      $('hint').textContent = HINTS[mode];
      $('mode-label').textContent = MODE_LABELS[mode];
    });
  });

  const simple = (id, url, okMsg) => {
    $(id).addEventListener('click', async () => {
      const r = await post(url, {});
      flash(r.ok ? okMsg : (r.error || '操作失败'));
      await loadState();
    });
  };
  simple('btn-auto-roi', '/api/calibrate/auto_roi', '已自动定位屏幕区域');
  $('btn-auto-icon').addEventListener('click', async () => {
    const r = await post('/api/calibrate/auto_icon', {});
    flash(r.ok ? '已自动找到播放图标' : (r.error || '操作失败'));
    lastTemplateReady = false;  // 强制下一轮刷新模板预览
    await loadState();
  });
  $('btn-clear-tpl').addEventListener('click', async () => {
    const r = await post('/api/calibrate/clear_template', {});
    flash(r.ok ? '模板已清除' : (r.error || '操作失败'));
    lastTemplateReady = false;
    await loadState();
  });
  simple('btn-ping', '/api/servo/ping', '执行端连接正常');
  simple('btn-click', '/api/servo/click', '已触发一次点击');
  simple('btn-home', '/api/servo/home', '舵机已回位');
  simple('btn-detach', '/api/servo/detach', '舵机已松开');

  $('btn-save').addEventListener('click', async () => {
    // 曝光那一块也一起带上，免得改了数字点“保存设置”却没反应
    if (cfg && cfg.camera) {
      const numOrNull = (id) => ($(id).value === '' ? null : Number($(id).value));
      cfg.camera.exposure = {
        mode: $('exp-mode').value,
        bias: numOrNull('exp-bias'),
        duration_ms: numOrNull('exp-duration'),
        iso: numOrNull('exp-iso')
      };
    }
    await post('/api/config', cfg);
    flash('设置已保存');
    await loadState();
  });

  $('btn-exp-apply').addEventListener('click', async () => {
    const body = {
      mode: $('exp-mode').value,
      bias: $('exp-bias').value === '' ? null : Number($('exp-bias').value),
      duration_ms: $('exp-duration').value === '' ? null : Number($('exp-duration').value),
      iso: $('exp-iso').value === '' ? null : Number($('exp-iso').value)
    };
    const r = await post('/api/camera/exposure', body);
    flash(r.ok ? '曝光已应用（已读回设备值）' : (r.error || '曝光设置未生效'));
    await loadState();
  });

  $('btn-exp-auto').addEventListener('click', async () => {
    const r = await post('/api/camera/exposure', { mode: 'auto', bias: 0 });
    flash(r.ok ? '已恢复自动曝光' : (r.error || '恢复自动失败'));
    await loadState();
  });

  $('btn-preview').addEventListener('click', async () => {
    const btn = $('btn-preview');
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = '检测中…（约 2 秒）';
    try {
      const r = await post('/api/detection/preview', {});
      flash(r.ok ? ('本次匹配度 ' + Number(r.score).toFixed(3)) : (r.error || '检测失败'));
    } catch (e) {
      flash('检测请求失败：' + (e.message || e));
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
    await loadState();
  });

  const slider = $('cal-slider');
  const sendAngle = async (angle) => {
    const now = Date.now();
    if (now - lastAngleSent < 90) return;
    lastAngleSent = now;
    await post('/api/servo/angle', { angle });
  };
  slider.addEventListener('pointerdown', () => { calDragging = true; });
  slider.addEventListener('pointerup', () => { calDragging = false; });
  slider.addEventListener('input', () => {
    $('cal-angle').textContent = Number(slider.value).toFixed(1) + '°';
    sendAngle(Number(slider.value));
  });

  $('cal-minus').addEventListener('click', async () => {
    slider.value = Number(slider.value) - 1;
    await sendAngle(Number(slider.value));
    await loadState();
  });
  $('cal-plus').addEventListener('click', async () => {
    slider.value = Number(slider.value) + 1;
    await sendAngle(Number(slider.value));
    await loadState();
  });
  $('cal-sweep').addEventListener('click', async () => {
    const r = await post('/api/servo/sweep', { action: 'start', step: 1, dwell: 0.1 });
    flash(r.ok ? '扫掠中：看到合适位置就点下方记录按钮' : (r.error || '启动失败'));
    await loadState();
  });
  $('cal-stop').addEventListener('click', async () => {
    await post('/api/servo/sweep', { action: 'stop' });
    flash('扫掠已停止');
    await loadState();
  });

  const recordAngle = async (field, label) => {
    const fresh = await api('/api/state');
    const angle = fresh.servo && fresh.servo.angle != null
      ? Number(fresh.servo.angle)
      : Number(slider.value);
    setPath(cfg, 'servo.' + field, Math.round(angle * 10) / 10);
    await post('/api/config', cfg);
    flash('已记录' + label + '：' + Math.round(angle) + '°（配置已保存）');
    await loadState();
  };
  $('cal-set-idle').addEventListener('click', () => recordAngle('idle_angle', '起始角度'));
  $('cal-set-press').addEventListener('click', () => recordAngle('press_angle', '点击角度'));
}

function bindMatchMode() {
  const onChange = async () => {
    if (!cfg) return;
    await applyMatchMode();
  };
  $('det-use-template').addEventListener('change', onChange);
  $('det-matchmode').addEventListener('change', onChange);
}

function bindEventPanel() {
  $('event-strip').addEventListener('click', (ev) => {
    const fig = ev.target.closest('.event-thumb');
    if (!fig) return;
    const id = fig.dataset.id;
    const meta = currentEvents.find((e) => String(e.id) === String(id));
    openLightbox(id, meta);
  });
  $('lightbox').addEventListener('click', closeLightbox);
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !$('lightbox').hidden) closeLightbox();
  });
}

bindConfigFields();
bindCanvas();
bindButtons();
bindMatchMode();
bindEventPanel();
loadState();
setInterval(loadState, 2000);
