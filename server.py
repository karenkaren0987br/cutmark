"""CUTMARK studio and render queue; run it on the rendering server."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from time import time
import math
import os
import secrets
import shutil
import tempfile
import uuid

from flask import Flask, Response, jsonify, request, send_from_directory
from PIL import Image

import engine
import media_library
import providers
from branding import Branding, DEFAULT_AVATAR


HERE = Path(__file__).resolve().parent
STORE = Path(tempfile.mkdtemp(prefix='cutmark-'))
STATIC = {'index.html', 'studio.css', 'studio.js', 'horizon.svg'}
STYLES = {'Сюжетный', 'Трендовый', 'Грустный', 'Батл', 'Сравнение'}
MAX_PENDING = 2
JOB_TTL = 60 * 90
MAX_PROJECTS = 6
MAX_VERSIONS = 8
PROJECT_COOKIE = 'cutmark_projects'
app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=160 * 1024 * 1024, MAX_FORM_PARTS=20)
jobs = {}
projects = {}
lock = Lock()
reference_search = Lock()
workers = ThreadPoolExecutor(max_workers=1)


@app.before_request
def protect():
    if request.path == '/healthz':
        return None
    # Cloud deploys must not expose the owner's quota to anonymous users.
    password = os.getenv('CUTMARK_ACCESS_PASSWORD', '')
    cloud = (os.getenv('SPACE_ID') or os.getenv('RENDER') or os.getenv('RENDER_EXTERNAL_URL')
             or os.getenv('CUTMARK_PUBLIC') == '1')
    if cloud and not password:
        return 'CUTMARK не настроен: добавь секрет CUTMARK_ACCESS_PASSWORD.', 503
    if password:
        auth = request.authorization
        supplied = (auth.password or '') if auth and auth.type == 'basic' else ''
        if not secrets.compare_digest(supplied.encode(), password.encode()):
            return Response('Требуется пароль CUTMARK.', 401,
                            {'WWW-Authenticate': 'Basic realm="CUTMARK", charset="UTF-8"'})
    if request.method == 'POST' and request.headers.get('X-Cutmark-Request') != '1':
        return jsonify(error='Открой монтаж из интерфейса CUTMARK.'), 403


@app.after_request
def protect_media(response):
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.get('/')
@app.get('/<name>')
def static(name='index.html'):
    if name not in STATIC:
        return 'Не найдено', 404
    return send_from_directory(HERE, name)


@app.get('/api/config')
def config():
    return jsonify(providers=providers.available(), maxClips=6, maxUploadMB=160,
                   referenceSearch=bool(os.getenv('GEMINI_API_KEY')),
                   autoMaterials=media_library.available(), quickEdit=bool(os.getenv('GEMINI_API_KEY')))


@app.post('/api/reference-preview')
def reference_preview():
    body = request.get_json(silent=True)
    supplied = body.get('url') if isinstance(body, dict) else None
    url = providers.youtube_reference(supplied) if isinstance(supplied, str) and len(supplied) <= 700 else None
    if not url:
        return jsonify(error='Нужна публичная ссылка YouTube или Shorts.'), 400
    if not reference_search.acquire(blocking=False):
        return jsonify(error='Уже разбираем ролик. Попробуй через минуту.'), 429
    try:
        report = providers.analyze_reference(url)
        character = report.get('character', '')[:100]
        scenes = media_library.for_character(media_library.read(), 'scene', character) if character else []
        return jsonify(character=character, needsClips=not bool(scenes),
                       track=report.get('track', ''), beforeDrop=report['before_drop'],
                       afterDrop=report['after_drop'], drop=report['drop_seconds'])
    except ValueError as error:
        return jsonify(error=str(error)), 502
    finally:
        reference_search.release()


@app.post('/api/references')
def references():
    body = request.get_json(silent=True)
    character = body.get('character') if isinstance(body, dict) else None
    style = body.get('style') if isinstance(body, dict) else None
    if not isinstance(character, str) or not character.strip() or len(character) > 100:
        return jsonify(error='Укажи персонажа.'), 400
    if not isinstance(style, str) or style not in STYLES:
        return jsonify(error='Укажи стиль эдита.'), 400
    if not reference_search.acquire(blocking=False):
        return jsonify(error='Уже ищем референсы. Попробуй чуть позже.'), 429
    try:
        return jsonify(items=providers.find_references(character.strip(), style))
    except ValueError as error:
        return jsonify(error=str(error)), 502
    finally:
        reference_search.release()


@app.get('/healthz')
def health():
    return jsonify(ok=True, features=['revisions', 'youtube-reference', 'quick-edit',
                                      'reference-timing', 'visual-reference-match'])


def number(value, minimum, maximum, title):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'{title}: требуется число.') from None
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise ValueError(f'{title}: от {minimum} до {maximum}.')
    return result


def prepare(form, files):
    available = {item['id'] for item in providers.available() if item['ready']}
    provider = form.get('provider', '')
    if provider not in available:
        raise ValueError('Выбери подключённый облачный ИИ. В настройках сервера нужен API-ключ.')
    clips = [f for f in files.getlist('clips') if f.filename]
    track, intro, avatar = (files.get(key) for key in ('track', 'intro', 'avatar'))
    quick = provider == 'gemini' and form.get('quick') == 'on' and bool(form.get('reference_url', '').strip())
    automatic = quick or (form.get('auto_materials') == 'on' and media_library.available())
    if len(clips) > 6 or (not clips and not automatic) or (not track and not automatic):
        raise ValueError('Добавь 1–6 видео и один трек.')
    character = form.get('character', '').strip()
    if not character:
        raise ValueError('Укажи персонажа.')
    ratio, style = form.get('ratio'), form.get('style')
    if ratio not in ('portrait', 'square') or style not in STYLES:
        raise ValueError('Проверь формат и стиль эдита.')
    options = {'character': character[:100], 'style': style, 'provider': provider, 'ratio': ratio,
               'direction': form.get('direction', '').strip()[:700],
               'nickname': ''.join(ch for ch in form.get('nickname', 'drillknight')
                                   if ch.isprintable())[:24] or 'drillknight',
                'intro_audio': form.get('intro_audio') == 'on',
                'intro_caption': form.get('intro_caption') == 'on',
                'auto_materials': automatic,
                'built_in_track': quick,
                'check_audio': provider == 'gemini' and form.get('check_audio') == 'on',
               'length': number(form.get('length', 18), 8, 25, 'Длина ролика'),
               'offset': number(form.get('offset', 0), 0, 120, 'Начало трека'),
               'intro_seconds': number(form.get('intro_seconds', 7), 3, 20, 'Интро')}
    return clips, track, intro, avatar, options


def save_media(folder, upload, filename):
    path = folder / filename
    upload.save(path)
    label = upload.filename.replace('\\', '/').split('/')[-1][:90]
    return path, label


def expire_jobs():
    # Versions share source files. Keep their project while any job is active.
    for project_id, project in list(projects.items()):
        versions = project['versions']
        if any(jobs[v]['status'] in ('queued', 'working') for v in versions):
            continue
        if time() - max(jobs[v]['updated'] for v in versions) <= JOB_TTL:
            continue
        for version in versions:
            del jobs[version]
            shutil.rmtree(STORE / version.hex, ignore_errors=True)
        del projects[project_id]


def owned_job(job_id):
    state = jobs.get(job_id)
    if state is not None and projects[state['project']]['owner'] == request.cookies.get(PROJECT_COOKIE):
        return state
    return None


def update(job_id, **values):
    with lock:
        jobs[job_id].update(values, updated=time())


def run(job_id, folder, options, avatar, *, sources=None, previous=None, revision=None):
    def progress(percent, stage):
        update(job_id, status='working', percent=percent, stage=stage)
    def brand_factory(w, h):
        return Branding(w, h, avatar=avatar or DEFAULT_AVATAR, hold_until=1.25,
                        nickname=options.get('nickname') or 'drillknight')
    try:
        if previous is None:
            plan = engine.plan_edit(*sources, options, progress)
        else:
            plan = engine.revise_edit(previous, options, revision, progress)
        result = engine.render_edit(folder, plan, options, progress, brand_factory)
        update(job_id, status='ready', percent=100, stage='MP4 готов', result=result, plan=plan)
    except (ValueError, OSError) as error:
        update(job_id, status='error', stage=str(error))
    except Exception:
        app.logger.exception('Render failed for job %s', job_id)
        update(job_id, status='error', stage='Сбой рендера: проверь формат и целостность файлов.')
    finally:
        if options.get('reference'):
            options['reference'][0].unlink(missing_ok=True)
        (folder / 'rendering.mp4').unlink(missing_ok=True)


@app.post('/api/jobs')
def create_job():
    try:
        clips, track, intro, avatar, options = prepare(request.form, request.files)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    reference = request.files.get('reference')
    raw_url = request.form.get('reference_url', '').strip()
    if (reference or raw_url) and options['provider'] != 'gemini':
        return jsonify(error='Для разбора видео-референса выбери Gemini.'), 400
    if raw_url:
        url = providers.youtube_reference(raw_url)
        if not url or reference:
            return jsonify(error='Укажи одну публичную ссылку YouTube/Shorts или приложи видео файлом.'), 400
        options['reference_url'] = url
    job_id = uuid.uuid4()
    owner = request.cookies.get(PROJECT_COOKIE)
    if not owner or len(owner) != 43:
        owner = secrets.token_urlsafe(32)
    with lock:
        expire_jobs()
        if sum(job['status'] in ('queued', 'working') for job in jobs.values()) >= MAX_PENDING:
            return jsonify(error='Очередь занята. Дождись готового ролика.'), 429
        if len(projects) >= MAX_PROJECTS:
            return jsonify(error='Хранилище временных проектов заполнено. Студия освободит его по мере истечения срока хранения.'), 429
        projects[job_id] = {'owner': owner, 'versions': [job_id],
                            'character': options['character'], 'style': options['style']}
        jobs[job_id] = {'status': 'queued', 'stage': 'Файлы приняты', 'percent': 0,
                        'updated': time(), 'project': job_id}
    folder = STORE / job_id.hex
    try:
        folder.mkdir()
        saved_clips = [save_media(folder, clip, f'clip-{i}.mp4') for i, clip in enumerate(clips)]
        saved_track = None
        if track:
            saved_track, options['track_label'] = save_media(folder, track, 'track.media')
        saved_intro = save_media(folder, intro, 'intro.mp4') if intro and intro.filename else None
        if reference:
            options['reference'] = save_media(folder, reference, 'reference.mp4')
        avatar_path = None
        if avatar and avatar.filename:
            avatar_path = save_media(folder, avatar, 'avatar.media')[0]
            with Image.open(avatar_path) as image:
                if max(image.size) > 4096:
                    raise ValueError('Аватарка должна быть не больше 4096 × 4096.')
                image.verify()
        with lock:
            projects[job_id].update(options={k: v for k, v in options.items() if k != 'reference'},
                                    avatar=avatar_path)
        workers.submit(run, job_id, folder, options, avatar_path,
                       sources=(saved_clips, saved_intro, saved_track))
    except (ValueError, OSError, Image.DecompressionBombError) as error:
        with lock:
            del jobs[job_id]
            del projects[job_id]
        shutil.rmtree(folder, ignore_errors=True)
        message = str(error) if isinstance(error, ValueError) else 'Не удалось сохранить файлы. Проверь аватарку.'
        return jsonify(error=message), 400
    response = jsonify(id=str(job_id))
    response.set_cookie(PROJECT_COOKIE, owner, httponly=True, samesite='Strict',
                        secure=request.is_secure or bool(os.getenv('RENDER_EXTERNAL_URL') or os.getenv('SPACE_ID')),
                        max_age=24 * 60 * 60)
    return response, 202


@app.post('/api/jobs/<uuid:job_id>/revise')
def revise_job(job_id):
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or type(body.get('keepIntro')) is not bool or
            type(body.get('keepDrop')) is not bool or not isinstance(body.get('note'), str) or
            len(body['note']) > 400):
        return jsonify(error='Проверь параметры новой версии.'), 400
    version = uuid.uuid4()
    with lock:
        expire_jobs()
        parent = owned_job(job_id)
        if not parent or parent['status'] != 'ready':
            return jsonify(error='Готовая версия не найдена или срок хранения истёк.'), 404
        project_id = parent['project']
        project = projects[project_id]
        if sum(job['status'] in ('queued', 'working') for job in jobs.values()) >= MAX_PENDING:
            return jsonify(error='Очередь занята. Дождись готового ролика.'), 429
        if len(project['versions']) >= MAX_VERSIONS:
            return jsonify(error='В проекте уже восемь версий.'), 429
        folder = STORE / version.hex
        folder.mkdir()
        project['versions'].append(version)
        jobs[version] = {'status': 'queued', 'stage': 'Версия в очереди', 'percent': 0,
                         'updated': time(), 'project': project_id}
        workers.submit(run, version, folder, project['options'], project['avatar'],
                       previous=parent['plan'], revision=body)
    return jsonify(id=str(version)), 202


@app.get('/api/jobs/<uuid:job_id>')
def job_status(job_id):
    with lock:
        expire_jobs()
        state = owned_job(job_id)
        if state is None:
            return jsonify(error='Монтаж не найден или срок хранения истёк.'), 404
        copy = {k: v for k, v in state.items() if k not in ('plan', 'project')}
        project = projects[state['project']]
        copy.update(id=str(job_id), character=project['character'], style=project['style'],
                    versions=[{'id': str(v), 'number': i, 'status': jobs[v]['status']}
                              for i, v in enumerate(project['versions'], 1)])
    if copy['status'] == 'ready':
        copy['video'] = f'/api/jobs/{job_id}/cutmark.mp4'
        copy['before'] = f'/api/jobs/{job_id}/before.jpg'
        copy['after'] = f'/api/jobs/{job_id}/after.jpg'
    return jsonify(copy)


@app.get('/api/jobs/<uuid:job_id>/<name>')
def job_media(job_id, name):
    if name not in ('cutmark.mp4', 'before.jpg', 'after.jpg'):
        return 'Не найдено', 404
    with lock:
        expire_jobs()
        if (owned_job(job_id) or {}).get('status') != 'ready':
            return 'Не найдено', 404
    return send_from_directory(STORE / job_id.hex, name, conditional=True,
                               as_attachment=request.args.get('download') == '1')


@app.errorhandler(413)
def too_large(_):
    return jsonify(error='Файлы больше 160 МБ. Загрузи более короткий сценпак или меньшие клипы.'), 413


if __name__ == '__main__':
    public = (os.getenv('CUTMARK_PUBLIC') == '1'
              or bool(os.getenv('SPACE_ID')) or bool(os.getenv('RENDER'))
              or bool(os.getenv('RENDER_EXTERNAL_URL')))
    host = os.getenv('HOST') or ('0.0.0.0' if public else '127.0.0.1')
    port = int(os.getenv('PORT', '7860'))
    try:
        from waitress import serve
    except ImportError:
        app.run(host=host, port=port, threaded=True)
    else:
        # Waitress streams request bodies to disk instead of buffering them.
        serve(app, host=host, port=port, threads=4, channel_timeout=600,
              max_request_body_size=160 * 1024 * 1024)
