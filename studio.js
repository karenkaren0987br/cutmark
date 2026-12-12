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
let searchEnabled = false;
let quickPreview = null;
const quickForm = byId('quick-edit');
const quickUrl = byId('quick-url');
const quickButton = byId('quick-create');

function quickStatus(message) {
  const status = byId('quick-status');
  status.textContent = message;
  status.hidden = !message;
}

function quickFields(needsCharacter, needsClips) {
  byId('quick-missing').hidden = !needsCharacter && !needsClips;
  for (const [name, required] of [['character', needsCharacter], ['clips', needsClips]]) {
    byId(`quick-${name}-field`).hidden = !required;
    const input = byId(`quick-${name}`);
    input.disabled = !required;
    input.required = required;
  }
}

quickUrl.addEventListener('input', () => {
  quickPreview = null;
  quickFields(false, false);
  byId('quick-character').value = '';
  byId('quick-clips').value = '';
  byId('quick-observation').hidden = true;
  quickStatus('');
});

quickForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (pending || quickButton.disabled) return;
  const url = quickUrl.value.trim();
  if (!quickPreview) {
    quickButton.disabled = true;
    quickUrl.readOnly = true;
    quickStatus('Смотрим интро и ищем дроп в ролике…');
    try {
      quickPreview = await jsonApi('/api/reference-preview', {
        method: 'POST', headers: { 'X-Cutmark-Request': '1', 'Content-Type': 'application/json' },
        body: JSON.stringify({ url }),
      });
      const observation = byId('quick-observation');
      observation.textContent = `В Shorts: ${timeLabel(quickPreview.beforeDrop.seconds)} — ${
        quickPreview.beforeDrop.visual}. Дроп ${timeLabel(quickPreview.drop)}. ${
        timeLabel(quickPreview.afterDrop.seconds)} — ${quickPreview.afterDrop.visual}.`;
      observation.hidden = false;
      if (quickPreview.needsClips || !quickPreview.character) {
        quickFields(!quickPreview.character, quickPreview.needsClips);
        byId('quick-missing-text').textContent = quickPreview.character
          ? `Референс готов. В студии пока нет чистых сцен: ${quickPreview.character}. Добавь сценпак; музыку подберёт студия.`
          : 'Референс готов. Имя героя не распознано. Укажи героя и приложи чистые сцены; музыку подберёт студия.';
        quickStatus('');
        byId(quickPreview.character ? 'quick-clips' : 'quick-character').focus();
        return;
      }
    } catch (reason) {
      quickStatus(reason.message);
      return;
    } finally {
      quickButton.disabled = false;
      quickUrl.readOnly = false;
    }
  }
  const settings = new FormData();
  for (const [key, value] of Object.entries({
    quick: 'on', reference_url: url, provider: 'gemini', style: 'Трендовый',
    ratio: 'portrait', character: quickPreview.character || byId('quick-character').value.trim(),
  })) settings.set(key, value);
  for (const file of byId('quick-clips').files) settings.append('clips', file);
  await submitEdit(settings, null, true);
});

for (const button of document.querySelectorAll('[data-workflow]')) {
  button.addEventListener('click', () => {
    const discover = button.dataset.workflow === 'discover';
    byId('brief-title').textContent = button.textContent.trim();
    byId('brief-description').textContent = !live
      ? 'Это макет брифа. Поиск и рендер доступны на сервере студии.'
      : discover && searchEnabled
        ? 'Укажи персонажа и найди видео с подходящим интро и дропом.'
        : 'Добавь свои сцены и трек. Хочешь повторить чей-то монтаж — приложи референс.';
    byId('discovery').hidden = !discover || !searchEnabled;
    byId('brief-style').value = discover ? 'Трендовый' : byId('style').value;
    byId('auto-materials').checked = discover && !byId('auto-materials-label').hidden;
    byId('auto-materials').dispatchEvent(new Event('change'));
    byId('check-audio').checked = discover && byId('provider').value === 'gemini';
    brief.showModal();
  });
}

byId('auto-materials').addEventListener('change', event => {
  byId('clip-files').required = live && !event.target.checked;
  byId('track-file').required = live && !event.target.checked;
});

byId('find-references').addEventListener('click', async event => {
  const button = event.currentTarget;
  const character = byId('brief-character');
  const status = byId('reference-status');
  const list = byId('reference-list');
  if (!character.reportValidity() || !character.value.trim()) {
    character.focus();
    return;
  }
  const query = { character: character.value.trim(), style: byId('brief-style').value };
  button.disabled = true;
  list.replaceChildren();
  status.textContent = 'Ищем ролики по открытым площадкам…';
  try {
    const { items } = await jsonApi('/api/references', {
      method: 'POST',
      headers: { 'X-Cutmark-Request': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify(query),
    });
    for (const item of items) {
      const row = document.createElement('li');
      const link = document.createElement('a');
      link.href = item.url;
      link.textContent = item.title;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      row.append(link);
      if (/^https:\/\/(?:www\.|m\.)?youtube\.com\/(?:shorts\/|watch\?)|^https:\/\/youtu\.be\//.test(item.url)) {
        const use = document.createElement('button');
        use.type = 'button';
        use.className = 'secondary';
        use.textContent = 'Взять за образец';
        use.addEventListener('click', () => {
          if (!quickForm.hidden) {
            brief.close();
            quickUrl.value = item.url;
            quickUrl.dispatchEvent(new Event('input'));
            quickUrl.focus();
            quickForm.requestSubmit();
            return;
          }
          byId('reference-url').value = item.url;
          byId('reference-file').value = '';
          byId('reference-input').open = true;
          byId('provider').value = 'gemini';
          byId('reference-url').focus();
        });
        row.append(' ', use);
      }
      list.append(row);
    }
    status.textContent = items.length
      ? `Подборка по запросу «${query.character}». Выбери YouTube или приложи видео референса.`
      : 'Поиск не вернул ссылки. Можно загрузить своё видео-референс.';
    if (items.length) byId('reference-input').open = true;
  } catch (reason) {
    status.textContent = reason.message;
  } finally {
    button.disabled = false;
  }
});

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

byId('revision').addEventListener('submit', async event => {
  event.preventDefault();
  const input = byId('revision-input');
  const text = input.value.trim();
  if (live && result) {
    await submitEdit(JSON.stringify({
      keepIntro: byId('keep-intro').checked,
      keepDrop: byId('keep-drop').checked,
      note: text,
    }), result.id);
    return;
  }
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

function showResult(job) {
  stop();
  updateProject(new Map([['character', job.character], ['style', job.style]]));
  result = job;
  for (const id of ['workspace', 'timeline', 'revision']) byId(id).hidden = false;
  byId('project-title').closest('.heading').hidden = false;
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
  for (const label of job.result.materials) {
    const row = document.createElement('div');
    row.className = 'asset';
    const name = document.createElement('b');
    name.textContent = label;
    row.append(name);
    list.append(row);
  }
  byId('asset-count').textContent = String(list.children.length).padStart(2, '0');
  ratio(job.result.ratio);
  byId('format-meta').textContent = `${job.result.width} × ${job.result.height}`;
  setPosition(drop);
  setRenderStatus('Проверенный MP4 готов. Нажми «Экспорт», чтобы скачать.', 100);
  byId('project-versions').hidden = false;
  byId('revision-locks').hidden = false;
  const picker = byId('version-picker');
  const versions = job.versions.filter(item => item.status === 'ready');
  picker.replaceChildren(...versions.map(item => new Option(`Версия ${item.number}`, item.id)));
  picker.value = job.id;
  byId('version-label').textContent = `ВЕРСИЯ ${versions.find(item => item.id === job.id).number}`;
  const report = byId('reference-report');
  report.replaceChildren();
  report.hidden = !job.result.reference && !job.result.audioCheck;
  if (job.result.reference) {
    const reference = job.result.reference;
    for (const [label, value] of [
      ['Подводка образца', reference.intro], ['Первый план дропа', reference.reveal],
      ['Развитие', reference.development], ['Возможный трек', reference.track || 'Не распознан'],
      ['Дроп в Shorts / в новом эдите', `${timeLabel(reference.drop_seconds)} / ${timeLabel(job.result.drop)}`],
      ['Голосовой тег в референсе', reference.voice_tag || 'Не замечен; это не подтверждение его отсутствия'],
      ['Реплика из референса', reference.quote],
    ]) {
      if (!value) continue;
      const line = document.createElement('small');
      line.textContent = `${label}: ${value}`;
      report.append(line);
    }
  }
  if (job.result.audioCheck) {
    const check = job.result.audioCheck;
    const line = document.createElement('small');
    line.textContent = {
      unknown: 'Трек: проверка голосовых меток не дала надёжного ответа.',
      not_heard: 'Трек: Gemini не услышал голосовой метки. Скрытые метки не проверены.',
      catalog: `Трек из проверенного каталога: ${check.detail}`,
      built_in: 'Трек: инструментальный бит CUTMARK вместо аудио из референса.',
    }[check.status] || '';
    report.append(line);
  }
  try { localStorage.setItem('cutmark-last-version', job.id); } catch { /* Browser storage unavailable. */ }
}

byId('version-picker').addEventListener('change', async event => {
  const picker = event.currentTarget;
  picker.disabled = true;
  try { showResult(await jsonApi(`/api/jobs/${picker.value}`)); }
  catch (reason) {
    picker.value = result.id;
    setRenderStatus(reason.message, 0);
  } finally { picker.disabled = false; }
});

async function submitEdit(body, parent, quick = false) {
  if (pending) return;
  pending = true;
  const button = quick ? quickButton : byId(parent ? 'revise-edit' : 'start-render');
  const picker = byId('version-picker');
  const error = byId('brief-error');
  button.disabled = true;
  if (quick) {
    quickUrl.readOnly = true;
    quickStatus('Готовим материалы для монтажа…');
  }
  picker.disabled = true;
  error.hidden = true;
  setRenderStatus(parent ? 'Запрашиваем новую версию…' : 'Отправляем исходники…', 0);
  try {
    const headers = { 'X-Cutmark-Request': '1' };
    if (parent) headers['Content-Type'] = 'application/json';
    const job = await jsonApi(parent ? `/api/jobs/${parent}/revise` : '/api/jobs', {
      method: 'POST', headers, body,
    });
    brief.close();
    setRenderStatus('Монтаж в очереди…', 2);
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 1700));
      const state = await jsonApi(`/api/jobs/${job.id}`);
      setRenderStatus(state.stage, state.percent);
      if (state.status === 'ready') {
        showResult(state);
        if (parent) byId('revision-input').value = '';
        if (quick) {
          quickStatus('Эдит готов — предпросмотр ниже.');
          byId('workspace').scrollIntoView({ block: 'start' });
        }
        break;
      }
      if (state.status === 'error') throw Error(state.stage);
    }
  } catch (reason) {
    setRenderStatus(reason.message, 0);
    if (quick) quickStatus(reason.message);
    if (brief.open) {
      error.hidden = false;
      error.textContent = reason.message;
    }
  } finally {
    pending = false;
    button.disabled = !quick && !parent && !byId('provider').value;
    if (quick) quickUrl.readOnly = false;
    picker.disabled = false;
  }
}

async function enableCloud() {
  if (!['http:', 'https:'].includes(location.protocol)) return;
  let config;
  try { config = await jsonApi('/api/config'); }
  catch { return; }
  live = true;
  searchEnabled = config.referenceSearch;
  quickForm.hidden = !config.quickEdit;
  byId('project-title').closest('.heading').hidden = true;
  for (const id of ['workspace', 'timeline', 'revision']) byId(id).hidden = true;
  byId('mode-label').textContent = 'Облако';
  byId('footer-mode').textContent = 'ОБЛАЧНОЕ ПЛАНИРОВАНИЕ И РЕНДЕР';
  byId('demo-brief').hidden = true;
  byId('cloud-brief').hidden = false;
  byId('revise-edit').textContent = 'Переделать после дропа';
  byId('auto-materials-label').hidden = !config.autoMaterials;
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
  try {
    const last = localStorage.getItem('cutmark-last-version');
    if (last && !pending) {
      const job = await jsonApi(`/api/jobs/${encodeURIComponent(last)}`);
      if (!pending && job.status === 'ready') showResult(job);
    }
  } catch { /* An expired temporary project does not prevent new edits. */ }
}

enableCloud();
