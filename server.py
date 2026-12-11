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
import providers
from branding import Branding, DEFAULT_AVATAR


HERE = Path(__file__).resolve().parent
STORE = Path(tempfile.mkdtemp(prefix='cutmark-'))
STATIC = {'index.html', 'studio.css', 'studio.js', 'horizon.svg'}
STYLES = {'Сюжетный', 'Трендовый', 'Грустный', 'Батл', 'Сравнение'}
MAX_PENDING = 2
JOB_TTL = 60 * 90
app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=160 * 1024 * 1024, MAX_FORM_PARTS=20)
jobs = {}
lock = Lock()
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
    return jsonify(providers=providers.available(), maxClips=6, maxUploadMB=160)


@app.get('/healthz')
def health():
    return jsonify(ok=True)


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
    if not 1 <= len(clips) <= 6 or not track or not track.filename:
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
    # Called with lock held, never remove in-progress jobs.
    expired = [job_id for job_id, state in jobs.items()
               if state['status'] in ('ready', 'error') and time() - state['updated'] > JOB_TTL]
    for job_id in expired:
        del jobs[job_id]
        shutil.rmtree(STORE / job_id.hex, ignore_errors=True)


def update(job_id, **values):
    with lock:
        jobs[job_id].update(values, updated=time())


def run(job_id, folder, clips, intro, track, options, avatar):
    def progress(percent, stage):
        update(job_id, status='working', percent=percent, stage=stage)
    def brand_factory(w, h):
        return Branding(w, h, avatar=avatar or DEFAULT_AVATAR, hold_until=1.25,
                        nickname=options.get('nickname') or 'drillknight')
    try:
        result = engine.compile_edit(folder, clips, intro, track, options, progress,
                                     brand_factory)
        update(job_id, status='ready', percent=100, stage='MP4 готов', result=result)
    except (ValueError, OSError) as error:
        update(job_id, status='error', stage=str(error))
    except Exception:
        app.logger.exception('Render failed for job %s', job_id)
        update(job_id, status='error', stage='Сбой рендера: проверь формат и целостность файлов.')
    finally:
        for path, _ in clips + ([intro] if intro else []):
            path.unlink(missing_ok=True)
        track.unlink(missing_ok=True)
        if avatar:
            avatar.unlink(missing_ok=True)
        (folder / 'rendering.mp4').unlink(missing_ok=True)


@app.post('/api/jobs')
def create_job():
    try:
        clips, track, intro, avatar, options = prepare(request.form, request.files)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    job_id = uuid.uuid4()
    with lock:
        expire_jobs()
        if sum(job['status'] in ('queued', 'working') for job in jobs.values()) >= MAX_PENDING:
            return jsonify(error='Очередь занята. Дождись готового ролика.'), 429
        jobs[job_id] = {'status': 'queued', 'stage': 'Файлы приняты', 'percent': 0, 'updated': time()}
    folder = STORE / job_id.hex
    try:
        folder.mkdir()
        saved_clips = [save_media(folder, clip, f'clip-{i}.mp4') for i, clip in enumerate(clips)]
        saved_track = save_media(folder, track, 'track.media')[0]
        saved_intro = save_media(folder, intro, 'intro.mp4') if intro and intro.filename else None
        avatar_path = None
        if avatar and avatar.filename:
            avatar_path = save_media(folder, avatar, 'avatar.media')[0]
            with Image.open(avatar_path) as image:
                if max(image.size) > 4096:
                    raise ValueError('Аватарка должна быть не больше 4096 × 4096.')
                image.verify()
        workers.submit(run, job_id, folder, saved_clips, saved_intro, saved_track, options, avatar_path)
    except (ValueError, OSError, Image.DecompressionBombError) as error:
        with lock:
            del jobs[job_id]
        shutil.rmtree(folder, ignore_errors=True)
        message = str(error) if isinstance(error, ValueError) else 'Не удалось сохранить файлы. Проверь аватарку.'
        return jsonify(error=message), 400
    return jsonify(id=str(job_id)), 202


@app.get('/api/jobs/<uuid:job_id>')
def job_status(job_id):
    with lock:
        expire_jobs()
        state = jobs.get(job_id)
        if state is None:
            return jsonify(error='Монтаж не найден или срок хранения истёк.'), 404
        copy = dict(state)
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
        if jobs.get(job_id, {}).get('status') != 'ready':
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
