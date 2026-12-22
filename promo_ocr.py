"""Bounded photo OCR queue; reuse cloud imports and recycle after local inference."""
import html
import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit
from collections import OrderedDict
from pathlib import Path

log = logging.getLogger('promo-ocr')
OCR_CHANNELS = frozenset({'bandurka34', 'magicproverka', 'team1uke', 'plusvibeee'})
CODE = re.compile(r'(?<![A-Z0-9])MD-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}(?![A-Z0-9])')
_ASCII_LOOKALIKE = str.maketrans({'А':'A','В':'B','С':'C','Е':'E','Н':'H','К':'K','М':'M',
                                 'О':'O','Р':'P','Т':'T','Х':'X','У':'Y','І':'I'})
MASKED_CODE = re.compile(r'(?<![A-Z0-9])MD-[A-Z0-9]{4}-[A-Z0-9]{4}-(\*{1,4})(?![A-Z0-9])',re.I)

def extract_codes(rows):
    found = {}
    for _, text, confidence in rows or []:
        if float(confidence) < .85:
            continue
        text = str(text).upper().translate(_ASCII_LOOKALIKE).translate(str.maketrans({'–':'-', '—':'-', '−':'-'}))
        text = re.sub(r'\s*-\s*', '-', text)
        for match in CODE.finditer(text):
            code = match.group()
            found[code] = {'code':code, 'confidence':round(float(confidence),3)}
    return list(found.values())

def photos_for_message(message):
    photo = getattr(message, 'photo', None)
    photos = [photo] if photo else []
    for p in getattr(getattr(message, 'rich_message', None), 'photos', []) or []:
        if not any(getattr(x,'id',None)==getattr(p,'id',None) for x in photos):
            photos.append(p)
    return photos


def photo_post_key(message, username):
    caption=getattr(message,'raw_text','') or getattr(message,'message','') or ''
    photo_ids=tuple(getattr(p,'id',None) for p in photos_for_message(message))
    digest=hashlib.blake2s(caption.encode('utf-8','replace'),digest_size=6).hexdigest()
    return (username.lower(),message.id,photo_ids+('caption:'+digest,))

def caption_cases(text, count=None):
    matches=re.findall(r'^\s*(\d+)[).]\s*Кейс\s+(.+?)(?=\s*\(|$)', text or '', re.M | re.I)
    if count is None:
        count = len(matches)
    if len(matches)!=count or [int(n) for n,_ in matches]!=list(range(1,count+1)):
        return []
    return [name.strip().strip('«»"') for _,name in matches]

def masked_codes_from_caption(text):
    return list(dict.fromkeys(m.group().upper() for m in MASKED_CODE.finditer(text or '')))

def puzzle_hint(caption):
    targets = set()
    for line in (caption or '').lower().splitlines():
        if re.search(r'\b(?:не|кроме|игнориру\w*|неправильн\w*)\b', line):
            continue
        if not re.search(r'\b(?:правильн|нужн|символ|букв|знак|бери|брать|ввод|читай|смотр|код)\w*', line):
            continue
        if re.search(r'\bсундук\w*|\bсундуч\w*',line):
            targets.add('chests')
        if re.search(r'\bбоч(?:к|ек|он)\w*',line):
            targets.add('barrels')
    return next(iter(targets)) if len(targets)==1 else None


def puzzle_order(codes, caption):
    hint = puzzle_hint(caption)
    for item in codes:
        if isinstance(item,dict) and 'chests' in item and 'barrels' in item:
            item['hint'] = hint
            item['code'] = item[hint or 'chests']
    return codes


def linked_case_names(text, labels, count):
    """Case link labels in visible caption order, paired to masked codes."""
    entries=[]
    for url,label in (labels or {}).items():
        try:parts=urlsplit(url)
        except ValueError:continue
        if (parts.scheme not in ('http','https') or (parts.hostname or '').lower() not in ('magic-drop.win','www.magic-drop.win')
                or not parts.path.lower().startswith('/case/')):continue
        pos=(text or '').casefold().find(str(label).casefold())
        if pos>=0:entries.append((pos,str(label).strip()))
    entries.sort(key=lambda item:item[0])
    names=[]
    for _,name in entries:
        if name not in names:names.append(name)
    return names if len(names)==count else []

def case_links_from_labels(names, labels):
    """Match caption case names to Telegram text-link entities safely."""
    def normalize(value):
        value=re.sub(r'<[^>]*>', '', str(value or ''))
        value=re.sub(r'^\s*кейс\s+', '', value, flags=re.I)
        return re.sub(r'[^\w]+', '', value, flags=re.UNICODE).casefold()
    result=[]
    for name in names:
        target=normalize(name);found=''
        for url,label in (labels or {}).items():
            try:parts=urlsplit(url)
            except ValueError:continue
            if (parts.scheme not in ('http','https') or (parts.hostname or '').lower() not in ('magic-drop.win','www.magic-drop.win')
                    or not parts.path.lower().startswith('/case/')):continue
            if target and normalize(label)==target:
                found=url
                break
        result.append(found)
    return result

def text_link_labels(message):
    """Read visible labels and URLs from Telegram's UTF-16 text entities."""
    from telethon import helpers
    from telethon.tl.types import MessageEntityTextUrl
    text=getattr(message,'message','') or getattr(message,'raw_text','') or ''
    source=helpers.add_surrogate(text);result={}
    for entity in getattr(message,'entities',None) or []:
        if isinstance(entity,MessageEntityTextUrl) and entity.url:
            label=helpers.del_surrogate(source[entity.offset:entity.offset+entity.length]).strip()
            if label:result[entity.url]=label
    return result


class OCRWorker:
    """Bounded cloud-only OCR worker. A stalled request must never start local OCR."""
    def __init__(self):
        self.process = None
        self.lock = asyncio.Lock()

    async def start(self):
        if self.process is not None and self.process.returncode is None:
            return
        env = dict(os.environ, OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1')
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, str(Path(__file__).resolve()), '--worker',
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, env=env)
        try:
            async with asyncio.timeout(20):
                line = await self.process.stdout.readline()
            ready = json.loads(line) if line else {}
            if not ready.get('worker_ready'):
                raise RuntimeError('OCR worker did not finish startup')
        except BaseException:
            await self.close()
            raise

    async def close(self):
        process, self.process = self.process, None
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()

    async def request(self, path, masked_codes=(), case_names=()):
        payload = json.dumps([str(path), masked_codes, case_names]).encode() + b'\n'
        async with self.lock:
            for attempt in range(2):
                await self.start()
                try:
                    # The cloud path is independently capped at 4.8s. Leave room
                    # for the local recovery path when the provider rejects a row.
                    async with asyncio.timeout(25):
                        self.process.stdin.write(payload)
                        await self.process.stdin.drain()
                        line = await self.process.stdout.readline()
                        if not line:
                            raise BrokenPipeError('OCR worker exited')
                        result = json.loads(line)
                        from bandwidth import traffic
                        traffic.add('OCR', result.pop('ocr_sent', 0))
                except (ConnectionError, json.JSONDecodeError):
                    await self.close()
                    if attempt:
                        raise
                    continue
                except BaseException:
                    await self.close()
                    raise
                if result.get('error'):
                    await self.close()
                    raise RuntimeError('OCR failed: ' + result['error'])
                if result.get('backend') not in ('groq-crops', 'groq-full-image', 'groq-masked-suffix', 'local-fallback'):
                    await self.close()
                    raise RuntimeError('OCR returned an unexpected backend')
                if result.get('backend') == 'local-fallback' or result.get('rss_mb', 0) > 180:
                    await self.close()
                    try:
                        await self.start()
                    except OSError:
                        log.warning('OCR preloading deferred')
                return result


class PhotoPromos:
    def __init__(self, client, destination, seen, save_promo, status, worker=None,
                 seen_posts=None, save_post=None):
        self.worker = worker or OCRWorker()
        self.client,self.destination,self.seen,self.save_promo,self.status=client,destination,seen,save_promo,status
        self.seen_posts = seen_posts if seen_posts is not None else set()
        self.save_post = save_post or (lambda key: None)
        # At most 4 x 10 historical posts plus room for live arrivals.
        self.queue = asyncio.PriorityQueue(maxsize=64)
        self.sequence = 0
        self.background_read = None
        self.accepted=OrderedDict()
        self.status['ocr']='ready'

    def enqueue(self, message, chat_id, username, title, case_labels=None, *, recovery=False):
        if (username or '').lower() not in OCR_CHANNELS:
            return False
        photos=photos_for_message(message)
        if not photos:return False
        key=photo_post_key(message,username)
        if key in self.accepted or key in self.seen_posts:return False
        if case_labels is None:case_labels=text_link_labels(message)
        caption = getattr(message,'raw_text','') or getattr(message,'message','') or ''
        priority = 2 if recovery else (0 if MASKED_CODE.search(caption) else 1)
        self.sequence += 1
        job = (key,photos,chat_id,username,title,caption,case_labels,time.monotonic())
        try:
            # Reserve one slot for the interrupted background job.
            if self.queue.qsize() >= self.queue.maxsize - 1:
                raise asyncio.QueueFull
            self.queue.put_nowait((priority, self.sequence, job))
        except asyncio.QueueFull:
            self.status['ocr_last_error']='queue_full'
            log.warning('Photo OCR queue full; post=%s chat=%s',message.id,chat_id)
            return False
        if not recovery and self.background_read is not None:
            if not self.background_read.cancelling():
                self.background_read.cancel()
        self.accepted[key]=None
        while len(self.accepted)>2000:self.accepted.popitem(last=False)
        self.status['ocr_pending']=self.queue.qsize()
        return True

    async def recover(self, configured):
        """Recover recent photos after restart; normal code dedup still applies."""
        for username in sorted(OCR_CHANNELS):
            try:
                entity = await self.client.get_entity(username)
                if not configured(entity):
                    continue
                messages = await self.client.get_messages(entity, limit=10)
                for message in reversed(messages):
                    if time.time() - message.date.timestamp() <= 7200:
                        self.enqueue(message, entity.id, username, getattr(entity, 'title', username), recovery=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('Photo OCR recovery channel=%s reason=%s', username, type(exc).__name__)

    async def recognize(self, photo, masked_codes=None, case_names=None, *, caption_names=None, post):
        with tempfile.TemporaryDirectory(prefix='halyava-ocr-') as directory:
            path=Path(directory)/'photo.jpg'
            started = time.monotonic()
            await asyncio.wait_for(self.client.download_media(photo,file=str(path)),30)
            download_seconds = time.monotonic() - started
            if not path.exists() or path.stat().st_size>12*1024*1024:
                raise ValueError('Image missing or too large')
            started = time.monotonic()
            result = await self.worker.request(path, masked_codes or [], case_names or caption_names or [])
            log.info('Photo OCR child chat=%s post=%s backend=%s download=%.3fs child=%.3fs stages=%s fallback=%s peak_rss_mb=%s rss_mb=%s',
                     *post, result.get('backend', 'local'), download_seconds, time.monotonic() - started,
                     result.get('timings', {}), result.get('fallback_reason', ''), result.get('peak_rss_mb', 'unknown'),
                     result.get('rss_mb', 'unknown'))
            self.last_backend = result.get('backend','local')
            self.last_fallback = result.get('fallback_reason','')
            return result['codes']

    async def publish(self,codes,post_id,username,title,chat_id=None,photos=None,caption=""):
        records={c['code']:c.get('case','') for c in codes if isinstance(c,dict)}
        values=[c['code'] if isinstance(c,dict) else c for c in codes]
        new=list(dict.fromkeys(c for c in values if c not in self.seen))
        if not new:return
        link=f'https://t.me/{username}/{post_id}' if username else (f'https://t.me/c/{str(chat_id).removeprefix("-100")}/{post_id}' if chat_id else '')
        import feed
        display=list(dict.fromkeys(values)) if photos else new
        lines=[]
        for code in display:
            case_url=next((item.get('case_url','') for item in codes if isinstance(item,dict) and item.get('code')==code),'')
            terms = feed.caption_terms(caption, records.get(code))
            block = feed.promo_block(code, records.get(code), case_url, terms=terms)
            item = next((c for c in codes if isinstance(c,dict) and c.get('code')==code), {})
            if 'chests' in item and 'barrels' in item:
                labels = {'chests':'Сундуки', 'barrels':'Бочки'}
                hint = item.get('hint')
                order = ('barrels','chests') if hint=='barrels' else ('chests','barrels')
                choices = []
                for key in order:
                    label = labels[key] + (' · по подсказке' if key==hint else '')
                    choices.append(f"{label}  <code>{html.escape(item[key])}</code>")
                block = block.replace(f'🔑 <code>{code}</code>', '\n'.join(choices), 1)
            lines.append(block)
        text=feed.magic_post('TELEGRAM', title or username or chat_id, link, lines,
                             '📷 Распознано с картинки · Проверь 0/O и 1/I')
        if photos and len(html.unescape(re.sub('<[^>]+>', '', text)).encode('utf-16-le'))//2<=1024:
            sent = await self.client.send_file(self.destination,photos[0] if len(photos)==1 else photos,caption=text,parse_mode='html')
        elif photos:
            await self.client.send_file(self.destination,photos[0] if len(photos)==1 else photos,caption='📷 '+link)
            sent = await self.client.send_message(self.destination,text,parse_mode='html',link_preview=False)
        else:
            sent = await self.client.send_message(self.destination,text,parse_mode='html',link_preview=False)
        for code in new:
            self.seen.add(code)
            self.save_promo(code,title or username or str(chat_id),'TELEGRAM',time.strftime('%H:%M:%S'))
        self.status['ocr_codes_sent']=self.status.get('ocr_codes_sent',0)+len(new)
        if isinstance(sent, list):
            sent = next(iter(sent), None)
        return getattr(sent, 'id', None)

    async def run(self):
        try:
            async with self.worker.lock:
                try:
                    await self.worker.start()
                except OSError:
                    log.warning('OCR preloading deferred')
            await self.process_queue()
        finally:
            async with self.worker.lock:
                await self.worker.close()

    async def read_post(self, photos, caption, case_labels, post):
        codes = []
        masked=masked_codes_from_caption(caption) if len(photos)==1 else []
        linked_names=linked_case_names(caption,case_labels,len(masked)) if masked else []
        caption_names = caption_cases(caption) if len(photos) == 1 else []
        if masked:
            linked_names = linked_names or [''] * len(masked)
            codes=await self.recognize(photos[0],masked,linked_names,post=post)
        else:
            for photo in photos:
                codes.extend(await self.recognize(photo,caption_names=caption_names,post=post))
        return puzzle_order(codes, caption)

    async def process_queue(self):
        while True:
            item = await self.queue.get()
            priority, _, job = item
            key,photos,chat_id,username,title,caption,case_labels,queued_at = job
            self.status['ocr']='processing';start=time.monotonic()
            try:
                read = self.read_post(photos, caption, case_labels, (chat_id,key[1]))
                if priority == 2:
                    # Only recognition is interruptible. Never cancel a send.
                    self.background_read = asyncio.create_task(read)
                    try:
                        codes = await self.background_read
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
                        self.queue.put_nowait(item)
                        continue
                    finally:
                        self.background_read = None
                else:
                    codes = await read
                names=caption_cases(caption,len(codes)) if len(photos)==1 else []
                if names:
                    codes=[dict(item,case=name) if isinstance(item,dict) else {'code':item,'case':name} for item,name in zip(codes,names)]
                names=[item.get('case','') if isinstance(item,dict) else '' for item in codes]
                links=case_links_from_labels(names,case_labels)
                codes=[dict(item,case_url=url) if isinstance(item,dict) else item for item,url in zip(codes,links)]
                send_started = time.monotonic()
                published_id = None
                for attempt in range(3):
                    try:
                        published_id = await self.publish(codes,key[1],username,title,chat_id,photos,caption)
                        break
                    except asyncio.CancelledError:raise
                    except Exception:
                        if attempt==2:raise
                        await asyncio.sleep(5)
                self.save_post(key)
                self.seen_posts.add(key)
                finished = time.monotonic()
                if priority != 2 or not self.status.get('ocr_live_seen'):
                    self.status.update(ocr_last_processed_at=int(time.time()),
                        ocr_backend=getattr(self, 'last_backend', 'unknown'),
                        ocr_fallback_reason=getattr(self, 'last_fallback', ''),
                        ocr_live_seen=priority != 2,
                        ocr_last_seconds=round(finished-start, 1),
                        ocr_wait_seconds=round(start-queued_at, 2),
                        ocr_total_seconds=round(finished-queued_at, 2))
                log.info('Photo OCR chat=%s post=%s codes=%s elapsed=%.1fs queue=%.3fs publish=%.3fs telegram_message_id=%s',
                         chat_id,key[1],len({c['code'] if isinstance(c,dict) else c for c in codes}),
                         finished-start,start-queued_at,finished-send_started,published_id)
            except asyncio.CancelledError:raise
            except Exception as exc:
                self.accepted.pop(key,None)
                self.status['ocr_last_error']=type(exc).__name__
                detail = str(exc).replace('\\n', ' ')[:120]
                self.status['ocr_last_error_detail']=detail
                log.warning('Photo OCR failed chat=%s post=%s reason=%s detail=%s',
                            chat_id,key[1],type(exc).__name__,detail)
            finally:
                self.queue.task_done()
                self.status['ocr_pending']=self.queue.qsize()
                self.status['ocr']='ready'

def refine_ones(crop, code):
    """Conservative 1 -> I correction for clear, separated white banner lettering.

    Require all 14 alphanumeric glyphs and agreement at three thresholds.
    No substitutions for other fonts, touching glyphs, O/0 or missing components.
    """
    import cv2
    gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
    positions=[i for i,c in enumerate(code) if c!='-']
    if len(positions)!=14 or crop.shape[0]<20:return code
    votes=[]
    for threshold in (160,180,200):
        _,mask=cv2.threshold(gray,threshold,255,cv2.THRESH_BINARY)
        _,_,stats,_=cv2.connectedComponentsWithStats(mask)
        glyphs=sorted((x,y,w,h,area) for x,y,w,h,area in stats[1:] if h>=crop.shape[0]*.55 and w>=2)
        if len(glyphs)!=14:return code
        heights=[g[3] for g in glyphs]
        if min(heights)/max(heights)<.8:return code
        corrected=set()
        for index,(x,y,w,h,area) in enumerate(glyphs):
            if code[positions[index]]!='1':continue
            if .10<=w/h<=.32 and area/(w*h)>=.90:
                corrected.add(positions[index])
        votes.append(corrected)
    agreed=set.intersection(*votes)
    return ''.join('I' if i in agreed else c for i,c in enumerate(code))


def recognize_image(engine,pixels):
    rows,_=engine(pixels)
    candidates=[]
    for box,text,score in rows or []:
        codes=extract_codes([(box,text,score)])
        if not codes:continue
        # Geometry is only safe when the detected line contains exactly one code.
        compact=re.sub(r'\s+', '', str(text).upper()).translate(str.maketrans({'–':'-','—':'-','−':'-'}))
        code=codes[0]['code']
        if len(codes)==1 and compact==code and '1' in code:
            xs=[v[0] for v in box];ys=[v[1] for v in box]
            crop=pixels[max(0,int(min(ys))-3):min(pixels.shape[0],int(max(ys))+4),max(0,int(min(xs))-3):min(pixels.shape[1],int(max(xs))+4)]
            if crop.size:codes[0]['code']=refine_ones(crop,code)
        candidates.extend(codes)
    return list({c['code']:c for c in candidates}.values())


def make_engine():
    from rapidocr_onnxruntime import RapidOCR
    from rapidocr_onnxruntime.ch_ppocr_det.utils import DetPreProcess
    engine = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1,
                      rec_batch_num=1, cls_batch_num=1, use_cls=False)
    # RapidOCR 1.4.4's default expands the SHORT edge to 736px. On wide
    # banners this blows up the detector tensor. Bound the LONG edge instead.
    detector = engine.text_det
    detector.get_preprocess = lambda _: DetPreProcess(736, 'max', detector.mean, detector.std)
    return engine


_LOCAL_ENGINE = None


def local_fallback(path):
    global _LOCAL_ENGINE
    from PIL import Image
    import numpy as np
    Image.MAX_IMAGE_PIXELS = 20_000_000
    if _LOCAL_ENGINE is None:
        _LOCAL_ENGINE = make_engine()
    with Image.open(path) as picture:
        picture = picture.convert('RGB')
        picture.thumbnail((1600, 1600))
        pixels = np.array(picture)[:, :, ::-1].copy()
    return recognize_image(_LOCAL_ENGINE, pixels)


def process_image(path, masked_codes, case_names):
    timings = {}
    if not os.getenv('GROQ_API_KEY'):
        raise RuntimeError('Cloud OCR is not configured')
    try:
        if masked_codes:
            from cloud_ocr import recognize_masked
            async def masked_request():
                return await asyncio.wait_for(asyncio.to_thread(
                    recognize_masked, path, os.environ['GROQ_API_KEY'], masked_codes, case_names), timeout=6.5)
            codes = asyncio.run(masked_request())
            return {'codes': codes, 'backend': 'groq-masked-suffix'}
        from cloud_ocr import recognize
        codes = recognize(path, os.environ['GROQ_API_KEY'], case_names, timings)
        backend = 'groq-full-image' if 'full_image' in timings else 'groq-crops'
        return {'codes': codes, 'backend': backend, 'timings': timings}
    except Exception as cloud_error:
        started = time.monotonic()
        try:
            codes = local_fallback(path)
            timings['local_fallback'] = round(time.monotonic() - started, 3)
            return {'codes': codes, 'backend': 'local-fallback',
                    'fallback_reason': type(cloud_error).__name__ + ':' + str(cloud_error)[:80],
                    'timings': timings}
        except Exception as local_error:
            raise RuntimeError('Cloud and local OCR failed: ' + type(cloud_error).__name__ + '/' +
                               type(local_error).__name__) from local_error


def main():
    if sys.argv[1] != '--worker':
        masked = json.loads(sys.argv[2]) if len(sys.argv) > 2 else []
        names = json.loads(sys.argv[3]) if len(sys.argv) > 3 else []
        print(json.dumps(process_image(sys.argv[1], masked, names)))
        return

    if os.getenv('GROQ_API_KEY'):
        # Import before the first post arrives. Keep RapidOCR lazy.
        import aiohttp
        import cv2
        import cloud_ocr
        from PIL import Image, ImageOps
        Image.init()

    print(json.dumps({'worker_ready': True}), flush=True)

    for job, line in enumerate(sys.stdin.buffer, 1):
        try:
            result = process_image(*json.loads(line))
            result['worker_job'] = job
            if sys.platform == 'linux':
                import resource
                result['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
                # Peak RSS can include the parent's footprint before exec.
                try:
                    pages = int(Path('/proc/self/statm').read_text().split()[1])
                    result['rss_mb'] = round(pages * os.sysconf('SC_PAGE_SIZE') / 2**20, 1)
                except (OSError, IndexError, ValueError):
                    pass
        except Exception as exc:
            result = {'error': type(exc).__name__}
        from bandwidth import traffic
        result['ocr_sent'] = traffic.by_source.pop('OCR', 0)
        print(json.dumps(result), flush=True)
        if result.get('backend') == 'local-fallback' or 'error' in result:
            return


if __name__ == '__main__':
    main()
