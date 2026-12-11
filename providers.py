"""Optional directors. Only the selected provider receives a request."""

import base64
import io
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont


GUIDE = Path(__file__).with_name('editing-guide.md').read_text(encoding='utf-8')
CLOUD = {
    'gemini': ('Gemini 3.5 Flash-Lite', 'GEMINI_API_KEY', 'CUTMARK_GEMINI_MODEL',
               'gemini-3.5-flash-lite'),
    'groq': ('Groq', 'GROQ_API_KEY', 'CUTMARK_GROQ_MODEL', 'openai/gpt-oss-20b'),
    'openrouter': ('OpenRouter Free', 'OPENROUTER_API_KEY', 'CUTMARK_OPENROUTER_MODEL',
                   'openrouter/free'),
}
# A deterministic planner for local rehearsals only. It is not a model and is
# never listed unless CUTMARK_DEV_STUB=1; cloud keys are still required in production.
REHEARSAL = ('Тест движка (без ИИ)', 'CUTMARK_DEV_STUB', '', 'rehearsal')


def api(url, body=None, headers=None, timeout=40):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
    request = Request(url, data=data, headers={'Content-Type': 'application/json', **(headers or {})})
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def available():
    items = [
        {'id': key, 'label': name, 'ready': bool(os.getenv(env)),
         'vision': key == 'gemini'}
        for key, (name, env, _, _) in CLOUD.items()
    ]
    if os.getenv('CUTMARK_DEV_STUB') == '1':
        items.insert(0, {'id': 'rehearsal', 'label': REHEARSAL[0], 'ready': True,
                         'vision': False})
    return items


def label_font(size):
    for path in ('C:/Windows/Fonts/segoeuib.ttf', '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                 'DejaVuSans-Bold.ttf'):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def contact_sheet(shots):
    w, h = 240, 165
    band = 30
    image = Image.new('RGB', (w * 4, h * ((len(shots) + 3) // 4)), '#121212')
    draw = ImageDraw.Draw(image)
    font = label_font(22)
    for i, shot in enumerate(shots):
        x, y = i % 4 * w, i // 4 * h
        thumb = Image.fromarray(shot.thumb[..., ::-1])
        thumb.thumbnail((w, h - band), Image.Resampling.LANCZOS)
        image.paste(thumb, (x + (w - thumb.width) // 2, y + band))
        draw.rectangle((x, y, x + w - 1, y + band - 2), fill='#0d0d0d')
        draw.text((x + 7, y + 3), f'ID {shot.id}', font=font, fill='#ffe066')
    output = io.BytesIO()
    image.save(output, format='JPEG', quality=84)
    return base64.b64encode(output.getvalue()).decode('ascii')


def rehearsal(shots, intro_ids, edit_ids):
    """Deterministic cut plan used to test the renderer without a cloud key."""
    editable = [shot for shot in shots if shot.id in edit_ids]
    reveal = max(editable, key=lambda shot: shot.motion)
    intro = [shot.id for shot in shots
             if shot.id in intro_ids and (shot.path != reveal.path or shot.scene != reveal.scene)]
    return {'intro': intro[:2] or [shot.id for shot in editable if shot is not reveal][:2],
            'reveal': reveal.id,
            'sequence': [shot.id for shot in sorted(editable, key=lambda x: -x.motion)]}


def choose(provider, request, shots, intro_ids, edit_ids, drop):
    if provider == 'rehearsal':
        if os.getenv('CUTMARK_DEV_STUB') != '1':
            raise ValueError('Тестовый режим выключен.')
        return rehearsal(shots, intro_ids, edit_ids)
    if provider not in CLOUD:
        raise ValueError('Неизвестный провайдер.')
    prompts = [
        'Edit an anime fan montage. Return JSON only. Do not add captions.',
        GUIDE,
    ]
    candidates = [
        {'id': shot.id, 'intro': shot.id in intro_ids, 'reveal': shot.id in edit_ids,
         'file': shot.label, 'seconds': round(shot.start, 1),
         'luma': round(shot.brightness), 'motion': round(shot.motion, 1)}
        for shot in shots
    ]
    context = json.dumps({'character': request['character'], 'style': request['style'],
                          'direction': request['direction'], 'drop_seconds': drop,
                          'candidates': candidates}, ensure_ascii=False)
    instructions = 'Return {"intro":[id,id],"reveal":id,"sequence":[id,id,id,id,id]}. ' \
                   'Use only eligible integer IDs. Intro can contain one ID. Never repeat the reveal in intro. ' \
                   f'Allowed intro IDs: {sorted(intro_ids)}. Allowed reveal and sequence IDs: {sorted(edit_ids)}.'
    messages = [{'role': 'system', 'content': '\n'.join(prompts)},
                {'role': 'user', 'content': context + '\n' + instructions}]
    _, env, model_env, default = CLOUD[provider]
    key = os.getenv(env)
    if not key:
        raise ValueError(f'Для {provider} задай {env} в настройках сервера.')
    model = os.getenv(model_env, default)
    try:
        if provider == 'gemini':
            if model != default:
                raise ValueError('Для бесплатного режима Gemini используется Flash-Lite.')
            response = api(
                f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
                {'systemInstruction': {'parts': [{'text': messages[0]['content']}]},
                 'contents': [{'role': 'user', 'parts': [
                     {'text': messages[1]['content']},
                     {'inline_data': {'mime_type': 'image/jpeg', 'data': contact_sheet(shots)}},
                 ]}],
                 'generationConfig': {'responseMimeType': 'application/json',
                                      'temperature': .15, 'maxOutputTokens': 2048}},
                {'x-goog-api-key': key})
            raw = ''.join(part.get('text', '') for part in response['candidates'][0]['content']['parts']
                          if not part.get('thought'))
        else:
            if provider == 'openrouter' and model != 'openrouter/free' and not model.endswith(':free'):
                raise ValueError('OpenRouter принимает только openrouter/free и модели :free.')
            base = ('https://api.groq.com/openai/v1' if provider == 'groq'
                    else 'https://openrouter.ai/api/v1')
            response = api(base + '/chat/completions', {
                'model': model, 'messages': messages, 'temperature': .15,
                'max_completion_tokens': 1400,
            }, {'Authorization': f'Bearer {key}'})
            raw = response['choices'][0]['message']['content']
        raw = (raw or '').strip()
        if not raw:
            raise ValueError(f'{provider} вернул пустой ответ. Проверь лимит и модель.')
        if raw.startswith('```'):
            raw = raw.partition('\n')[2].rsplit('```', 1)[0]
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError('Модель вернула не монтажный план.')
        return result
    except HTTPError as error:
        raise ValueError(f'{provider} вернул HTTP {error.code}. Проверь ключ, лимит и модель.') from None
    except (URLError, TimeoutError, OSError, KeyError, IndexError, TypeError, json.JSONDecodeError):
        raise ValueError(f'{provider} недоступен или вернул некорректный план.') from None
