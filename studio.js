let duration = 18.46;
let drop = 7.2;
let live = false;
let pending = false;
let result = null;
let position = drop;
let playOrigin = null;
let animation = 0;
let toastTimer = 0;
let version = 2;

const byId = id => document.getElementById(id);
const seek = byId('seek');
const play = byId('play-demo');
const artwork = byId('artwork');
const video = byId('render-video');
const timeLabel = seconds => `00:${seconds.toFixed(2).padStart(5, '0')}`;

function setPosition(seconds) {
  position = Math.min(duration, Math.max(0, seconds));
  seek.value = position;
  byId('timecode').textContent = timeLabel(position);
  byId('frame-index').textContent = `КАДР ${String(Math.round(position * 60)).padStart(4, '0')}`;
  artwork.dataset.phase = position < drop ? 'intro' : position < drop + .9 ? 'drop' : 'montage';
  byId('phase-label').textContent = { intro: 'ИНТРО', drop: 'ДРОП', montage: 'МОНТАЖ' }[artwork.dataset.phase];
}

function stop() {
  if (result) video.pause();
  if (animation) cancelAnimationFrame(animation);
  animation = 0;
  playOrigin = null;
  play.querySelector('use').setAttribute('href', '#play');
  play.setAttribute('aria-label', 'Воспроизвести');
}

function jump(seconds) {
  stop();
  setPosition(seconds);
  if (result) video.currentTime = position;
}

function tick(now) {
  if (playOrigin === null) playOrigin = now - position * 1000;
  setPosition((now - playOrigin) / 1000);
  if (position >= duration) stop();
  else animation = requestAnimationFrame(tick);
}

play.addEventListener('click', () => {
  if (result) {
    if (video.paused) video.play().catch(() => notify('Браузер не смог открыть MP4.'));
    else video.pause();
    return;
  }
  if (animation) {
    stop();
    return;
  }
  if (position >= duration) setPosition(0);
  play.querySelector('use').setAttribute('href', '#pause');
  play.setAttribute('aria-label', 'Пауза');
  animation = requestAnimationFrame(tick);
});
video.addEventListener('timeupdate', () => setPosition(video.currentTime));
for (const event of ['play', 'pause', 'ended']) {
  video.addEventListener(event, () => {
    play.querySelector('use').setAttribute('href', video.paused || video.ended ? '#play' : '#pause');
    play.setAttribute('aria-label', video.paused || video.ended ? 'Воспроизвести' : 'Пауза');
  });
}

seek.addEventListener('input', () => jump(Number(seek.value)));
byId('go-start').addEventListener('click', () => jump(0));
byId('go-end').addEventListener('click', () => jump(duration));
byId('drop-marker').addEventListener('click', () => jump(drop));
document.querySelectorAll('[data-position]').forEach(button => {
  button.addEventListener('click', () => {
    jump(button.classList.contains('edit') ? drop : Number(button.dataset.position));
    if (!button.classList.contains('asset')) return;
    document.querySelector('.asset.chosen')?.classList.remove('chosen');
    button.classList.add('chosen');
  });
});

function ratio(mode) {
  const square = mode === 'square';
  artwork.classList.toggle('square', square);
  document.querySelectorAll('[data-ratio]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.ratio === mode));
  });
  byId('format-meta').textContent = square ? '1080 × 1080' : '1080 × 1920';
  byId('preview-mode').textContent = `${square ? '1:1' : '9:16'} · ${result ? '60 FPS' : 'ДЕМО-КАДРЫ'}`;
}
document.querySelectorAll('[data-ratio]').forEach(button =>
  button.addEventListener('click', () => {
    if (result) {
      byId('brief-format').value = button.dataset.ratio;
      brief.showModal();
      return;
    }
    ratio(button.dataset.ratio);
  }));

function notify(message) {
  const toast = byId('toast');
  clearTimeout(toastTimer);
  toast.textContent = message;
  toast.hidden = false;
  toastTimer = setTimeout(() => { toast.hidden = true; }, 4200);
}

const brief = byId('brief-dialog');
const comparison = byId('compare-dialog');
byId('new-project').addEventListener('click', () => brief.showModal());
byId('compare').addEventListener('click', () => {
  stop();
  byId('compare-time').textContent = `СКЛЕЙКА · ${timeLabel(drop)}`;
  comparison.querySelectorAll('.artwork').forEach(frame => {
    frame.classList.toggle('square', artwork.classList.contains('square'));
  });
  comparison.showModal();
});
document.querySelectorAll('[data-close]').forEach(button =>
  button.addEventListener('click', () => button.closest('dialog').close()));
byId('export-demo').addEventListener('click', () => {
  if (result) {
    const link = document.createElement('a');
    link.href = `${result.video}?download=1`;
    link.click();
  } else if (live) {
    if (!pending) brief.showModal();
    else notify('Монтаж ещё собирается.');
  } else notify('Макет интерфейса: экспорт MP4 пока не подключён.');
});

function updateProject(form) {
  const name = form.get('character').trim();
  byId('character').value = name;
  byId('style').value = form.get('style');
  byId('project-path').textContent = name;
  const period = document.createElement('span');
  period.textContent = '.';
  byId('project-title').replaceChildren(name, period);
  version = 1;
  byId('version-label').textContent = 'ВЕРСИЯ 01';
  byId('notes').replaceChildren();
  byId('notes').hidden = true;
}

byId('brief').addEventListener('submit', async event => {
  event.preventDefault();
  const element = event.currentTarget;
  const form = new FormData(element);
  const name = form.get('character').trim();
  if (!name) return;
  if (live) {
    await submitEdit(form);
    return;
  }
  updateProject(form);
  const stock = byId('asset-list').querySelectorAll('.asset');
  stock[1].querySelector('b').textContent = byId('brief-intro').value;
  stock[2].querySelector('b').textContent = form.get('music').trim() || 'Трек ещё не выбран';
  ratio(form.get('ratio'));
  jump(0);
  brief.close();
  element.reset();
  notify('Бриф принят. На таймлайне открыт демонстрационный монтаж.');
});

byId('import').addEventListener('click', () => {
  if (live) brief.showModal();
  else byId('file-picker').click();
});
byId('file-picker').addEventListener('change', event => {
  const list = byId('asset-list');
  for (const file of event.target.files) {
    const entry = document.createElement('div');
    entry.className = 'asset';
    const thumb = document.createElement('span');
    thumb.className = `asset-thumb ${file.type.startsWith('audio') ? 'thumb-audio' : 'thumb-night'}`;
    const details = document.createElement('span');
    const name = document.createElement('b');
    const state = document.createElement('small');
    name.textContent = file.name;
    state.textContent = 'ЛОКАЛЬНЫЙ ФАЙЛ';
    details.append(name, state);
    entry.append(thumb, details);
    list.append(entry);
  }
  byId('asset-count').textContent = String(list.children.length).padStart(2, '0');
  notify('Файлы добавлены в макет. На сервер они не отправляются.');
  event.target.value = '';
});

byId('revision').addEventListener('submit', event => {
  event.preventDefault();
  const input = byId('revision-input');
  const text = input.value.trim();
  if (!text) return;
  const note = document.createElement('li');
  note.textContent = text;
  byId('notes').append(note);
  byId('notes').hidden = false;
  byId('version-label').textContent = `ВЕРСИЯ ${String(++version).padStart(2, '0')}`;
  input.value = '';
  notify('Заметка добавлена. В макете она не меняет видео.');
});

const peaks = Array.from({ length: 155 }, (_, i) => {
  const energy = i < 60 ? 4.5 : 9;
  const amplitude = 1.2 + (Math.sin(i * 2.07) ** 2) * energy + (i % 9 === 0 ? 2.7 : 0);
  const x = (i + .5) * 800 / 155;
  return `M${x.toFixed(1)} ${(15 - amplitude).toFixed(1)}v${(amplitude * 2).toFixed(1)}`;
});
byId('waveform').setAttribute('d', peaks.join(' '));
setPosition(drop);

function setRenderStatus(message, percent) {
  byId('render-state').hidden = false;
  byId('render-stage').textContent = message;
  byId('render-progress').value = percent;
}

async function jsonApi(path, options) {
  const response = await fetch(path, options);
  let data;
  try { data = await response.json(); }
  catch { throw Error(`Сервер вернул HTTP ${response.status}.`); }
  if (!response.ok) throw Error(data.error || `Сервер вернул HTTP ${response.status}.`);
  return data;
}

function showResult(job, form) {
  stop();
  updateProject(form);
  result = job;
  duration = job.result.duration;
  drop = job.result.drop;
  seek.max = duration;
  artwork.hidden = true;
  video.hidden = false;
  video.src = job.video;
  video.addEventListener('loadedmetadata', () => { video.currentTime = drop; }, { once: true });
  byId('compare-before').src = job.before;
  byId('compare-before').hidden = false;
  byId('compare-after').src = job.after;
  byId('compare-after').hidden = false;
  comparison.querySelectorAll('.artwork').forEach(frame => { frame.hidden = true; });
  byId('drop-time').textContent = timeLabel(drop);
  byId('duration-meta').textContent = timeLabel(duration);
  byId('track-work').style.setProperty('--drop', `${drop / duration * 100}%`);
  document.querySelectorAll('.ruler span').forEach((mark, i) => {
    mark.textContent = `00:${String(Math.round(i * duration / 5)).padStart(2, '0')}`;
  });
  if (Array.isArray(job.result.wave)) {
    const wave = job.result.wave;
    byId('waveform').setAttribute('d', wave.map((amplitude, i) =>
      `M${(i / wave.length * 800).toFixed(1)} ${(15 - amplitude * 13).toFixed(1)}v${(amplitude * 26).toFixed(1)}`
    ).join(' '));
  }
  const list = byId('asset-list');
  list.replaceChildren();
  for (const file of [...form.getAll('clips'), form.get('intro'), form.get('track')]) {
    if (!file?.name) continue;
    const row = document.createElement('div');
    row.className = 'asset';
    const name = document.createElement('b');
    name.textContent = file.name;
    row.append(name);
    list.append(row);
  }
  byId('asset-count').textContent = String(list.children.length).padStart(2, '0');
  ratio(job.result.ratio);
  setPosition(drop);
  setRenderStatus('Проверенный MP4 готов. Нажми «Экспорт», чтобы скачать.', 100);
}

async function submitEdit(form) {
  if (pending) return;
  pending = true;
  const button = byId('start-render');
  const error = byId('brief-error');
  button.disabled = true;
  error.hidden = true;
  setRenderStatus('Отправляем исходники…', 0);
  try {
    const job = await jsonApi('/api/jobs', {
      method: 'POST', headers: { 'X-Cutmark-Request': '1' }, body: form,
    });
    brief.close();
    setRenderStatus('Монтаж в очереди…', 2);
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 1700));
      const state = await jsonApi(`/api/jobs/${job.id}`);
      setRenderStatus(state.stage, state.percent);
      if (state.status === 'ready') {
        showResult(state, form);
        break;
      }
      if (state.status === 'error') throw Error(state.stage);
    }
  } catch (reason) {
    setRenderStatus(reason.message, 0);
    if (brief.open) {
      error.hidden = false;
      error.textContent = reason.message;
    }
  } finally {
    pending = false;
    button.disabled = !byId('provider').value;
  }
}

async function enableCloud() {
  if (!['http:', 'https:'].includes(location.protocol)) return;
  let config;
  try { config = await jsonApi('/api/config'); }
  catch { return; }
  live = true;
  byId('mode-label').textContent = 'Облако';
  byId('footer-mode').textContent = 'ОБЛАЧНОЕ ПЛАНИРОВАНИЕ И РЕНДЕР';
  byId('demo-brief').hidden = true;
  byId('cloud-brief').hidden = false;
  byId('clip-files').required = true;
  byId('track-file').required = true;
  byId('start-render').querySelector('span').textContent = 'Собрать эдит';
  const select = byId('provider');
  for (const provider of config.providers) {
    const option = new Option(provider.ready ? provider.label : `${provider.label} — нужен ключ`, provider.id);
    option.disabled = !provider.ready;
    select.add(option);
  }
  const first = config.providers.find(provider => provider.ready);
  select.value = first?.id || '';
  byId('start-render').disabled = !first;
  byId('provider-hint').textContent = first
    ? 'Выбери подключённую модель. Обработка видео идёт на сервере.'
    : 'В настройках сервера пока нет ключа Gemini, Groq или OpenRouter.';
}

enableCloud();
