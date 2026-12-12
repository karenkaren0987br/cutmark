"""Scene selection, audio timing and the server-side MP4 renderer."""

from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
import io
import hashlib
import math
import os
import wave

# A single decoder thread keeps the peak buffer small on 2-vCPU hosts.
os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS', 'threads;1')

import av
import cv2
import numpy as np
from PIL import Image, ImageDraw

import providers
import media_library
from branding import blend, layer


FPS = 60
RATE = 44100
cv2.setNumThreads(1)


@dataclass
class Sample:
    id: int
    path: Path
    label: str
    start: float
    end: float
    motion: float
    brightness: float
    thumb: np.ndarray
    scene: int


@dataclass
class Cut:
    first: int
    last: int
    source: Sample
    velocity: bool


@dataclass
class Edit:
    timeline: list
    shots: list
    hits: list
    intro: Sample | None
    music: np.ndarray
    drop: int
    width: int
    height: int
    caption: str
    reference_report: dict | None = None
    materials: tuple = ()
    audio_check: dict | None = None


def scan_source(path, label, offset):
    """Sample motion and split scene packs at strong picture changes."""
    rows = []
    with av.open(str(path)) as container:
        if not container.streams.video:
            raise ValueError(f'Нет видео: {label}')
        stream = container.streams.video[0]
        zero = float((stream.start_time or 0) * stream.time_base)
        step, after = .125, 0.0
        end = 0.0
        previous = None
        for frame in container.decode(stream):
            t = float(frame.time or 0) - zero
            if t >= 100:
                break
            end = t + 1 / float(stream.average_rate or 30)
            if t < after:
                continue
            width = 160
            height = max(2, round(width * frame.height / max(1, frame.width)))
            thumb = frame.reformat(width=width, height=min(height, 250),
                                   format='bgr24').to_ndarray()
            gray = cv2.resize(cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY), (32, 32))
            motion = float(cv2.absdiff(gray, previous).mean()) if previous is not None else 0.0
            rows.append((t, motion, float(gray.mean()), thumb))
            previous = gray
            after += step
    if end < .50 or not rows:
        raise ValueError(f'Клип слишком короткий: {label}')

    boundaries = [0.0]
    for time, motion, _, _ in rows:
        if motion > 40 and time - boundaries[-1] >= .45:
            boundaries.append(time)
    boundaries.append(end)
    shots = []
    for scene, (start, stop) in enumerate(zip(boundaries, boundaries[1:])):
        if stop - start < .45:
            continue
        parts = max(1, math.ceil((stop - start) / 3))
        for a, b in zip(np.linspace(start, stop, parts + 1)[:-1],
                        np.linspace(start, stop, parts + 1)[1:]):
            frames = [row for row in rows if a <= row[0] < b]
            if not frames:
                continue
            middle = frames[len(frames) // 2]
            motion = np.median([min(row[1], 40) for row in frames])
            shots.append(Sample(offset + len(shots), path, label, float(a), float(b),
                                float(motion), middle[2], middle[3], scene))
    if not shots:
        raise ValueError(f'Не удалось найти пригодные планы: {label}')
    return shots, end


def read_audio(path, start, duration):
    with av.open(str(path)) as container:
        if not container.streams.audio:
            raise ValueError('В выбранном треке нет аудиодорожки.')
        converter = av.AudioResampler(format='fltp', layout='stereo', rate=RATE)
        pieces = []
        collected = 0
        required = math.ceil((start + duration) * RATE)
        for frame in container.decode(audio=0):
            for part in converter.resample(frame):
                pieces.append(part.to_ndarray())
                collected += part.samples
            if collected >= required:
                break
        if collected < required:
            pieces.extend(part.to_ndarray() for part in converter.resample(None))
    if not pieces:
        raise ValueError('Не удалось прочитать трек.')
    return np.concatenate(pieces, axis=1)[:, round(start * RATE):required].copy()


def soundtrack(path, start, duration):
    audio = read_audio(path, start, duration)
    if audio.shape[1] < 8 * RATE or np.max(np.abs(audio)) < .005:
        raise ValueError('Нужен слышимый отрывок трека длиной хотя бы 8 секунд.')
    return audio


def attacks(audio):
    signal = audio.mean(axis=0)[::2]
    sample_rate = RATE / 2
    window, hop = 768, 110
    windows = np.lib.stride_tricks.sliding_window_view(signal, window)[::hop]
    spectrum = np.abs(np.fft.rfft(windows * np.hanning(window)))
    bands = (slice(1, 7), slice(7, 45), slice(45, 200))
    envelope = np.stack([np.log1p(8 * np.sqrt(np.mean(spectrum[:, b] ** 2, axis=1)))
                         for b in bands], axis=1)
    flux = np.maximum(0, np.diff(envelope, axis=0))
    score = (flux / np.maximum(.012, np.quantile(flux, .94, axis=0))) @ [.68, .25, .07]
    hits = []
    for k in range(1, len(score) - 1):
        if score[k] >= max(.66, score[k - 1]) and score[k] > score[k + 1]:
            seconds = ((k + 1) * hop + window / 2) / sample_rate
            hits.append((round(seconds * FPS), float(score[k])))
    kept = {}
    for frame, power in sorted(hits, key=lambda hit: -hit[1]):
        if all(frame + delta not in kept for delta in range(-5, 6)):
            kept[frame] = power
    return sorted(kept.items())


def select_drop(hits, total, preferred):
    viable = [(frame, strength) for frame, strength in hits if 3 * FPS <= frame <= total - 3 * FPS]
    if not viable:
        raise ValueError('Не нашёл удара для дропа. Возьми отрывок с заметным басом.')
    near = [hit for hit in viable if abs(hit[0] / FPS - preferred) <= 2.2]
    return max(near or viable, key=lambda hit: hit[1] / (1 + .3 * abs(hit[0]/FPS - preferred)))[0]


def near(a, b, tolerance=1.2):
    """True when two scenes are contiguous pieces of one camera shot."""
    if a.path != b.path:
        return False
    gap = max(0.0, max(a.start, b.start) - min(a.end, b.end))
    return gap < tolerance


def similar(a, b, threshold=9.0):
    """True when two scene mid-frames look like the same camera shot."""
    left = cv2.cvtColor(cv2.resize(a.thumb, (32, 32), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY).astype(np.float32)
    right = cv2.cvtColor(cv2.resize(b.thumb, (32, 32), interpolation=cv2.INTER_AREA),
                         cv2.COLOR_BGR2GRAY).astype(np.float32)
    return float(np.mean(np.abs(left - right))) < threshold


def distinct(a, b, *, allow_near=False):
    if a.path == b.path and a.scene == b.scene:
        return False
    # Scene detection splits one continuous shot at flashes and fades;
    # adjacent pieces must never straddle the drop or repeat back to back.
    if not allow_near and near(a, b):
        return False
    return not similar(a, b)


def make_timeline(shots, hits, cut_at, total, intro, reply, *,
                  locked_intro=(), locked_reveal=None, previous=(), reference=None):
    selected = {shot.id: shot for shot in shots}
    valid = lambda value: type(value) is int and value in selected
    raw_reveal = locked_reveal if locked_reveal is not None else reply.get('reveal')
    if not valid(raw_reveal):
        raise ValueError('Модель не выбрала существующий кадр дропа. Повтори или смени провайдера.')
    reveal = selected[raw_reveal]
    if locked_intro:
        timeline = list(locked_intro)
        if locked_reveal is None and not distinct(timeline[-1].source, reveal, allow_near=True):
            reveal = next((shot for shot in shots if distinct(timeline[-1].source, shot)), None)
            if reveal is None:
                raise ValueError('Не найден новый кадр дропа, отличный от закреплённого интро.')
    elif intro is None:
        choices = reply.get('intro')
        choices = [selected[i] for i in choices if valid(i) and distinct(selected[i], reveal)] \
            if isinstance(choices, list) else []
        if not choices:
            choices = [s for s in shots if distinct(s, reveal)]
        if not choices:
            # A two-shot clip may have a genuine hard cut between adjacent scenes.
            choices = [s for s in shots if distinct(s, reveal, allow_near=True)]
        if not choices:
            raise ValueError('Нужны разные планы для интро и дропа. Добавь другой клип или отдельное интро.')
        first = choices[0]
        second = next((shot for shot in choices[1:] if distinct(shot, first)), None)
        if second is None and first.end - first.start < cut_at / FPS * .75:
            second = next((shot for shot in shots if distinct(shot, first) and distinct(shot, reveal)), None)
        if second is not None:
            target = round(cut_at * .52)
            marks = [f for f, _ in hits if .32 * cut_at <= f <= .66 * cut_at]
            boundary = min(marks, key=lambda f: abs(f - target)) if marks else target
            timeline = [Cut(0, boundary, first, False), Cut(boundary, cut_at, second, False)]
        else:
            timeline = [Cut(0, cut_at, first, False)]
    else:
        timeline = [Cut(0, cut_at, intro, False)]

    ordering = reply.get('sequence')
    pool = [selected[i] for i in dict.fromkeys(v for v in ordering if valid(v))] \
        if isinstance(ordering, list) else []
    pool.extend(shot for shot in sorted(shots, key=lambda x: -x.motion)
                if all(shot.id != item.id for item in pool))
    boundaries = [cut_at]
    strongest = max(strength for _, strength in hits)
    for frame, power in hits:
        gap = frame - boundaries[-1]
        if gap < round(.40 * FPS) or total - frame < round(.5 * FPS):
            continue
        if gap >= round(1.05 * FPS) or power >= strongest * .25:
            boundaries.append(frame)
    if reference and reference.get('cut_seconds'):
        # Preserve the reference's pacing, snapping its relative cut positions
        # to the nearest usable attack in the independent output track.
        observed = [cut_at]
        for second in reference['cut_seconds']:
            target = cut_at + round((second - reference['drop_seconds']) * FPS)
            candidates = [frame for frame, _ in hits
                          if frame - observed[-1] >= round(.35 * FPS)
                          and total - frame >= round(.4 * FPS)
                          and abs(frame - target) <= round(.23 * FPS)]
            if candidates:
                observed.append(min(candidates, key=lambda frame: abs(frame - target)))
        if len(observed) > 1:
            # Keep beat-based cuts in any long stretch the analysis did not cover.
            fallback = {frame for start, stop in zip(observed, [*observed[1:], total])
                        if stop - start > round(1.8 * FPS) for frame in boundaries
                        if start + round(.35 * FPS) <= frame <= stop - round(.35 * FPS)}
            boundaries = sorted(set(observed) | fallback)
    boundaries.append(total)
    last = None
    used = set()
    previous_at = {cut.first: cut.source.id for cut in previous}
    for index, (first, stop) in enumerate(zip(boundaries, boundaries[1:])):
        if index == 0:
            shot = reveal
        else:
            options = [p for p in pool if distinct(p, last) and p.id not in used]
            if not options:
                options = [p for p in pool if p.id not in used and distinct(p, last, allow_near=True)]
            if not options:
                options = [p for p in pool if distinct(p, last)]
            if not options:
                options = [p for p in pool if distinct(p, last, allow_near=True)]
            if not options:
                raise ValueError('После дропа нужен хотя бы ещё один отличный от него план.')
            if reference:
                fresh = [p for p in options if all(
                    distinct(p, selected[seen], allow_near=True) for seen in used)]
                if fresh:
                    options = fresh
            shot = next((p for p in options if p.id != previous_at.get(first)), options[0])
        used.add(shot.id)
        timeline.append(Cut(first, stop, shot, stop - first <= FPS * 1.7))
        last = shot
    return timeline


def crop(frame, width, height, zoom, shift=0):
    h, w = frame.shape[:2]
    scale = max(width / w, height / h) * zoom
    y = min(0, max(height - h * scale, (height - h * scale) * .40))
    x = min(0, max(width - w * scale, (width - w * scale) / 2 + shift))
    matrix = np.float32([[scale, 0, x], [0, scale, y]])
    return cv2.warpAffine(frame, matrix, (width, height), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_REPLICATE)


def mux_music(container, stream, music):
    for i in range(0, music.shape[1], 1024):
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(music[:, i:i + 1024]),
                                           format='fltp', layout='stereo')
        frame.sample_rate = RATE
        frame.time_base = Fraction(1, RATE)
        frame.pts = i
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode(None):
        container.mux(packet)


def caption_sprite(text, width):
    font = providers.label_font(max(12, round(width * .045)))
    left, top, right, bottom = font.getbbox(text, stroke_width=2)
    image = Image.new('RGBA', (right - left + 20, bottom - top + 16))
    ImageDraw.Draw(image).text((10 - left, 8 - top), text, font=font,
                              fill='#fff8da', stroke_width=2, stroke_fill='#151511')
    if image.width > width * .86:
        image.thumbnail((round(width * .86), image.height), Image.Resampling.LANCZOS)
    return layer(image), (width - image.width) // 2


def render(path, timeline, music, width, height, drop, progress, brand=None, caption=''):
    captures = {}
    positions = {}
    title = caption_sprite(caption, width) if caption else None
    try:
        with av.open(str(path), 'w', format='mp4',
                     options={'movflags': '+faststart'}) as container:
            video = container.add_stream('libx264', rate=FPS, options={
                'crf': '18', 'preset': 'veryfast', 'threads': '2',
            })
            video.width, video.height = width, height
            video.pix_fmt = 'yuv420p'
            video.time_base = Fraction(1, FPS)
            audio = container.add_stream('aac', rate=RATE)
            audio.layout = 'stereo'
            for cut in timeline:
                key = str(cut.source.path)
                capture = captures.get(key)
                if capture is None:
                    capture = cv2.VideoCapture(key)
                    if not capture.isOpened():
                        capture.release()
                        raise ValueError(f'Не удалось открыть фрагмент {cut.source.label}.')
                    captures[key] = capture
                rate = capture.get(cv2.CAP_PROP_FPS)
                if rate <= 0:
                    raise ValueError(f'Не удалось открыть фрагмент {cut.source.label}.')
                span = min(cut.source.end - cut.source.start, (cut.last - cut.first) / FPS * 1.12)
                source_frame = max(0, round(cut.source.start * rate))
                if positions.get(key) != source_frame:
                    if not capture.set(cv2.CAP_PROP_POS_FRAMES, source_frame):
                        raise ValueError(f'Не удалось перемотать {cut.source.label}.')
                    positions[key] = source_frame
                image = None
                for n in range(cut.first, cut.last):
                    phase = (n - cut.first) / (cut.last - cut.first)
                    # Change the source time, separately from the camera zoom.
                    ramp = phase + .32 * math.sin(math.tau * phase) / math.tau if cut.velocity else phase
                    target = min(math.ceil(cut.source.end * rate) - 1,
                                 round((cut.source.start + ramp * span) * rate))
                    while image is None or positions[key] <= target:
                        ok, next_frame = capture.read()
                        if not ok:
                            if image is None:
                                raise ValueError(f'Ошибка декодирования: {cut.source.label}')
                            positions[key] = target + 1
                            break
                        image = next_frame
                        positions[key] += 1
                    dt = (n - cut.first) / FPS
                    impact = math.exp(-24 * dt) if cut.velocity else 0
                    zoom = 1.0 + impact * (.11 if cut.first == drop else .05)
                    frame = crop(image, width, height, zoom, math.sin(dt * 55) * impact * 5)
                    if cut.first == drop and 0 < dt < .10:
                        frame = cv2.convertScaleAbs(frame, alpha=1, beta=14 * impact)
                    if brand:
                        brand.apply(frame, n / FPS)
                    if title and FPS * .55 <= n < drop - FPS * .15:
                        blend(frame, title[0], title[1], round(height * .61))
                    vf = av.VideoFrame.from_ndarray(frame, format='bgr24')
                    vf.pts = n
                    for packet in video.encode(vf):
                        container.mux(packet)
                progress(40 + round(50 * cut.last / timeline[-1].last), 'Собираем видео и звук')
            for packet in video.encode(None):
                container.mux(packet)
            mux_music(container, audio, music)
    finally:
        for capture in captures.values():
            capture.release()


def verify(path, total, drop):
    images = {}
    count = 0
    with av.open(str(path)) as container:
        for count, frame in enumerate(container.decode(video=0), 1):
            if count in (drop, drop + 1):
                image = frame.to_image()
                image.thumbnail((360, 640))
                images[count] = image
        if len(images) != 2 or count != total:
            raise ValueError('Финальный файл не прошёл проверку видеокадров.')
    with av.open(str(path)) as container:
        rate = container.streams.audio[0].rate
        length = sum(frame.samples for frame in container.decode(audio=0)) / rate
        if abs(total / FPS - length) > .07:
            raise ValueError('Звук и видео не совпали по длительности.')
    for suffix, frame_number in [('before', drop), ('after', drop + 1)]:
        images[frame_number].save(path.with_name(suffix + '.jpg'), quality=88)


def memory_scale():
    """Cap the render scale on memory-limited containers (Render free: 512 MB)."""
    override = os.getenv('CUTMARK_RENDER_SCALE')
    if override:
        return min(1.0, max(.25, float(override)))
    for path in ('/sys/fs/cgroup/memory.max',
                 '/sys/fs/cgroup/memory/memory.limit_in_bytes'):
        try:
            raw = Path(path).read_text().strip()
        except OSError:
            continue
        if raw in ('max', ''):
            continue
        try:
            limit = int(raw)
        except ValueError:
            continue
        if 0 < limit < 320_000_000:
            return .5
    return 1.0


def check_track(music):
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(RATE // 3)
        audio.writeframes((music.mean(axis=0)[::3].clip(-1, 1) * 32767).astype('<i2').tobytes())
    return providers.inspect_track(buffer.getvalue())


def house_beat(length, preferred, bpm):
    """An original instrumental bed for projects without a separate track."""
    step = 60 / bpm
    drop = round(min(length - 2.5, max(.8, preferred)) * FPS)
    anchor = drop / FPS
    t = np.arange(round(length * RATE), dtype=np.float32) / RATE
    phase = np.remainder(t - anchor + 1 / RATE, step)
    beat_index = np.floor((t - anchor + 1 / RATE) / step).astype(np.int32)
    notes = np.array([55, 55, 65.406, 48.999], dtype=np.float32)
    bass_hz = notes[(beat_index // 2) % len(notes)]
    bass = np.tanh(1.8 * np.sin(math.tau * bass_hz * phase)) * np.exp(-4 * phase)
    kick = np.sin(math.tau * (49 * phase + 3 * (1 - np.exp(-29 * phase)))) * np.exp(-19 * phase)
    noise = np.random.default_rng(73).uniform(-1, 1, size=t.size).astype(np.float32)
    hats = noise * np.exp(-70 * np.remainder(phase, step / 2))
    snare = noise * np.exp(-18 * phase) * (beat_index % 2 != 0)
    arp = np.sin(math.tau * 4 * bass_hz * phase) * np.exp(-9 * phase)
    signal = np.where(t < anchor, .10 * arp + .035 * hats,
                      .39 * kick + .25 * bass + .15 * snare + .07 * hats + .1 * arp)
    signal *= np.minimum(1, np.clip((length - t) / .085, 0, 1))
    return np.stack((signal, signal)).astype(np.float32), drop


def plan_edit(clips, intro_file, track, options, progress):
    intro = None
    preferred = options['intro_seconds']
    report = None
    if options.get('reference_url'):
        progress(10, 'Gemini смотрит видео по ссылке')
        report = providers.analyze_reference(options['reference_url'])
        preferred = report.get('drop_seconds', preferred)
        options = {**options, 'video_reference': report}
    if options.get('reference'):
        progress(10, 'Разбираем подводку и удар в референсе')
        path, label = options['reference']
        same_sizes = [source for source, _ in clips if source.stat().st_size == path.stat().st_size]
        if same_sizes:
            with path.open('rb') as reference_file:
                digest = hashlib.file_digest(reference_file, 'sha256').digest()
            for source in same_sizes:
                with source.open('rb') as footage:
                    if hashlib.file_digest(footage, 'sha256').digest() == digest:
                        raise ValueError('Одно видео загружено как референс и как исходник. '
                                         'Для нового монтажа добавь отдельный сценпак.')
        frames, seconds = scan_source(path, label, 200000)
        try:
            reference_audio = soundtrack(path, 0, min(seconds, 25))
            reference_total = reference_audio.shape[1] * FPS // RATE
            reference_drop = select_drop(attacks(reference_audio), reference_total, preferred) / FPS
        except ValueError:
            raise ValueError('В референсе нужен слышимый трек и заметный удар. '
                             'Загрузи другой ролик или убери референс.') from None
        reveal = min((sample for sample in frames if sample.start >= reference_drop - .25),
                     key=lambda sample: abs(sample.start - reference_drop), default=None)
        setup = [sample for sample in frames if reveal and sample.start < reveal.start]
        if not setup or reveal.start > reference_drop + 1.5:
            raise ValueError('В референсе не удалось выделить подводку и отдельный план дропа.')
        setup = [setup[0], setup[-1]] if len(setup) > 1 else setup
        development = [sample for sample in frames if reveal.end <= sample.start < 25][:3]
        options = {**options, 'reference_shots': [*setup, reveal, *development],
                   'reference_reveal': reveal.id}
        preferred = reference_drop
    catalog = media_library.read() if options.get('auto_materials') else []
    if not clips:
        clips = media_library.for_character(catalog, 'scene', options['character'])[:6]
    if not clips:
        raise ValueError('В каталоге нет чистых сцен этого персонажа. Загрузи свой сценпак.')

    progress(13, 'Подбираем трек и ищем сильные удары')
    audio_check = None
    generated_drop = None
    track_label = options.get('track_label', track.name if track else '')
    music = soundtrack(track, options['offset'], options['length']) if track else None
    if music is not None and options.get('check_audio'):
        audio_check = check_track(music)
        if audio_check['status'] == 'tag':
            music = None
    if music is None:
        title = (report or {}).get('track', '')
        for candidate, label in media_library.tracks(catalog, title, options['style']):
            try:
                music = soundtrack(candidate, 0, options['length'])
                select_drop(attacks(music), music.shape[1] * FPS // RATE, preferred)
            except (ValueError, OSError):
                music = None
                continue
            track_label = label
            audio_check = {'status': 'catalog', 'detail': label}
            break
        if music is None and options.get('built_in_track'):
            length = options['length']
            if report and report.get('duration_seconds'):
                length = min(length, max(8., report['duration_seconds'], preferred + 2.5))
            music, generated_drop = house_beat(length, preferred, (report or {}).get('bpm', 146))
            track_label = 'Инструментальный бит CUTMARK'
            audio_check = {'status': 'built_in'}
        if music is None:
            if audio_check and audio_check['status'] == 'tag':
                raise ValueError('Gemini услышал возможный голосовой тег, а подходящей замены в каталоге нет. '
                                 'Выбери отдельную чистую версию трека.')
            raise ValueError('В каталоге нет подходящей отдельной аудиодорожки. Загрузи свой трек.')
    total = music.shape[1] * FPS // RATE
    music = music[:, :round(total * RATE / FPS)]
    hits = attacks(music)
    generated_intro = False
    if not intro_file and (report or {}).get('quote'):
        catalog_intros = media_library.for_character(catalog, 'intro', options['character'])
        if catalog_intros:
            intro_file = catalog_intros[0]
            generated_intro = True
    if intro_file:
        frames, seconds = scan_source(intro_file[0], intro_file[1], 100000)
        intro = frames[0]
        intro.start, intro.end = 0.0, seconds
        preferred = min(20, seconds)
    drop = generated_drop if generated_drop is not None else select_drop(hits, total, min(20, preferred))
    progress(17, 'Находим планы в исходниках')
    scene_pools = []
    offset = 0
    for path, label in clips:
        found, _ = scan_source(path, label, offset)
        offset += len(found)
        scene_pools.append(sorted(found, key=lambda s: (abs(s.brightness - 112) > 80, -s.motion)))
    # Round-robin across source files so a dense scene pack cannot crowd out other clips.
    shots = [pool[k] for k in range(max(map(len, scene_pools))) for pool in scene_pools if k < len(pool)][:24]
    model_shots = shots + ([intro] if intro is not None else [])
    editable = {shot.id for shot in shots}
    progress(30, 'Облачный ИИ подбирает подводку и раскрытие')
    reply = providers.choose(options['provider'], options, model_shots,
                             {intro.id} if intro is not None else editable, editable, drop / FPS)
    timeline = make_timeline(shots, hits, drop, total, intro, reply, reference=report)
    if intro_file and (options.get('intro_audio') or generated_intro):
        # An unretimed spoken track must follow the original video time.
        if intro.end < drop / FPS and not generated_intro:
            raise ValueError('Интро короче выбранного дропа. Дай более длинное интро или отключи звук интро.')
        timeline[0].source.end = min(intro.end, drop / FPS)
        voice = read_audio(intro.path, 0, drop / FPS)
        n = min(voice.shape[1], round(drop / FPS * RATE))
        if n > 0:
            envelope = np.ones(n, np.float32)
            fade = min(n, round(.12 * RATE))
            envelope[-fade:] = np.linspace(1, 0, fade)
            music[:, :n] = np.clip(music[:, :n] * (1 - .64 * envelope)
                                    + voice[:, :n] * (.82 * envelope), -.98, .98)
    width, height = (1080, 1920) if options['ratio'] == 'portrait' else (1080, 1080)
    # Explicit option wins; otherwise respect CUTMARK_RENDER_SCALE and small boxes.
    scale = min(1.0, max(.25, float(options.get('scale') or memory_scale())))
    width, height = (round(width * scale / 2) * 2, round(height * scale / 2) * 2)
    materials = tuple(label for _, label in clips + ([intro_file] if intro_file else [])) + (track_label,)
    return Edit(timeline, shots, hits, intro, music, drop, width, height,
                edit_caption(reply, options), report, materials, audio_check)


def edit_caption(reply, options):
    caption = reply.get('caption')
    return (' '.join(caption.split())[:42] if options.get('intro_caption')
            and isinstance(caption, str) else '')


def revise_edit(edit, options, revision, progress):
    progress(30, 'Подбираем новую последовательность')
    kept_intro = [cut for cut in edit.timeline if cut.first < edit.drop]
    kept_reveal = next(cut.source for cut in edit.timeline if cut.first == edit.drop)
    ids = {shot.id for shot in edit.shots}
    intro_ids = {edit.intro.id} if edit.intro else ids
    shots = edit.shots + ([edit.intro] if edit.intro else [])
    locked_intro = revision['keepIntro']
    locked_drop = revision['keepDrop']
    direction = (options['direction'] + '\nНовая версия: ' + revision['note'] +
                 '\nМеняй развитие после дропа. Следуй отметкам о закреплённых планах.')
    brief = {**options, 'direction': direction, 'intro_caption': options['intro_caption'] and not locked_intro,
             'video_reference': edit.reference_report,
             'revision': {'keepIntro': locked_intro, 'keepDrop': locked_drop,
                          'intro': [c.source.id for c in kept_intro],
                          'reveal': kept_reveal.id,
                          'previous': [c.source.id for c in edit.timeline if c.first > edit.drop]}}
    reply = providers.choose(options['provider'], brief, shots, intro_ids, ids, edit.drop / FPS)
    timeline = make_timeline(edit.shots, edit.hits, edit.drop, edit.timeline[-1].last,
                             edit.intro, reply, locked_intro=kept_intro if locked_intro else (),
                             locked_reveal=kept_reveal.id if locked_drop else None,
                             previous=edit.timeline, reference=edit.reference_report)
    if [c.source.id for c in timeline] == [c.source.id for c in edit.timeline]:
        raise ValueError('Не хватает других планов для новой версии. Попробуй снять одну из фиксаций.')
    caption = edit.caption if locked_intro else edit_caption(reply, options)
    return replace(edit, timeline=timeline, caption=caption)


def render_edit(folder, edit, options, progress, avatar_factory=None):
    drop, width, height = edit.drop, edit.width, edit.height
    total = edit.timeline[-1].last
    brand = avatar_factory(width, height) if avatar_factory else None
    staged = folder / 'rendering.mp4'
    render(staged, edit.timeline, edit.music, width, height, drop, progress, brand, edit.caption)
    progress(94, 'Проверяем MP4')
    verify(staged, total, drop)
    staged.rename(folder / 'cutmark.mp4')
    peaks = [np.max(np.abs(chunk)) for chunk in np.array_split(edit.music.mean(axis=0), 155)]
    normalizer = max(.03, float(np.quantile(peaks, .96)))
    wave = [round(min(1, float(peak) / normalizer), 3) for peak in peaks]
    return {'duration': total / FPS, 'drop': drop / FPS, 'dropFrame': drop, 'wave': wave,
            'reference': edit.reference_report, 'materials': edit.materials, 'audioCheck': edit.audio_check,
            'ratio': options['ratio'], 'width': width, 'height': height,
            'cuts': [{'time': cut.first / FPS, 'source': cut.source.label,
                      'in': round(cut.source.start, 2)}
                      for cut in edit.timeline]}


def compile_edit(folder, clips, intro_file, track, options, progress, avatar_factory=None):
    edit = plan_edit(clips, intro_file, track, options, progress)
    return render_edit(folder, edit, options, progress, avatar_factory)
